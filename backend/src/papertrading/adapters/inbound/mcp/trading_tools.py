"""The seven trading tools (U16 to U19) over the paper account. Results are short text lines;
the structured part carries the same numbers for clients that read it.

No tool changes the admin settings: top-up and reset are REST only.
"""

from collections.abc import Iterable
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp import futures_tools as futures
from papertrading.adapters.inbound.mcp.formatters import iso_time
from papertrading.adapters.inbound.mcp.tools import (
    ToolFailure,
    _text,
    reports_failures,
    tool_errors,
)
from papertrading.application import margin_requests as margin
from papertrading.application.algo_orders import AlgoService, unavailable, view
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.margin_orders import MarginOrders
from papertrading.application.parsing import parse_member, parse_optional
from papertrading.application.ports import LedgerRow, Ticker
from papertrading.application.trading import (
    QUOTE_ASSETS,
    LegArgs,
    ListArgs,
    PlaceArgs,
    PositionRow,
    Trading,
)
from papertrading.application.wallets import WalletService
from papertrading.domain.algo import request_from_mapping
from papertrading.domain.errors import fmt_decimal, shape_error
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.models import (
    Fill,
    Order,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

HISTORY_LINES = 20
PAGE_MAX = 50
ORDER_STATUSES = ("open", "history", "trades")
_ZERO = Decimal("0")
_CENT = Decimal("0.01")


def _dec(name: str, value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError):
        raise ToolFailure(
            shape_error(name, f"{name} must be a number, got {value!r}").info
        ) from None
    if not parsed.is_finite():
        raise ToolFailure(shape_error(name, f"{name} must be a finite number").info)
    return parsed


def _pct(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value.quantize(_CENT):+}%"


def _stats_line(t: Ticker) -> str:
    return (
        f"24h {_pct(t.change_pct)}, high {_fmt(t.high)}, low {_fmt(t.low)}, "
        f"quote volume {_usd(t.quote_volume)} USDT"
    )


def _ticker_line(t: Ticker) -> str:
    return f"{t.symbol} last {_fmt(t.last)}; {_stats_line(t)}"


def _ticker_dict(t: Ticker) -> dict[str, str | None]:
    return {
        "symbol": t.symbol,
        "last": _fmt(t.last),
        "change_pct": _pct(t.change_pct),
        "high": _fmt(t.high),
        "low": _fmt(t.low),
        "quote_volume": _usd(t.quote_volume),
    }


def _fmt(value: Decimal | None) -> str:
    return "n/a" if value is None else fmt_decimal(value)


def _usd(value: Decimal | None) -> str:
    """A USDT amount to the cent, rounded down; a model reads this, not a ledger."""
    if value is None:
        return "n/a"
    return fmt_decimal(value.quantize(_CENT, rounding=ROUND_DOWN))


def _usd_signed(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    text = _usd(value)
    return text if value < _ZERO else f"+{text}"


def _fees_text(fills: Iterable[Fill]) -> str:
    totals: dict[str, Decimal] = {}
    for fill in fills:
        totals[fill.commission_asset] = totals.get(fill.commission_asset, _ZERO) + fill.commission
    if not totals:
        return "fee 0"
    return "fee " + ", ".join(f"{_fmt(v)} {a}" for a, v in sorted(totals.items()))


def _avg(order: Order) -> Decimal | None:
    if order.executed_qty <= _ZERO:
        return None
    return order.cummulative_quote_qty / order.executed_qty


def _size_text(order: Order) -> str:
    if order.orig_quote_order_qty is not None:
        return f"quote {_fmt(order.orig_quote_order_qty)}"
    return _fmt(order.orig_qty)


def _price_text(order: Order) -> str:
    parts: list[str] = []
    if order.price is not None:
        parts.append(f"@ {_fmt(order.price)}")
    if order.stop_price is not None:
        parts.append(f"stop {_fmt(order.stop_price)}")
    if order.trailing_delta is not None:
        parts.append(f"trailing {order.trailing_delta} bips")
    return " ".join(parts)


def order_line(order: Order, lock: tuple[str, Decimal] | None, fills: list[Fill]) -> str:
    head = f"order {order.order_id} {order.status} {order.type} {order.side} "
    head += f"{_size_text(order)} {order.symbol}"
    price = _price_text(order)
    if price:
        head += f" {price}"
    if order.status in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED):
        if lock is not None and lock[1] > _ZERO:
            head += f" (locked {_fmt(lock[1])} {lock[0]})"
        return head
    if order.executed_qty > _ZERO:
        avg = _avg(order)
        return (
            f"{head}: filled {_fmt(order.executed_qty)} @ {_fmt(avg)} avg, "
            f"{len(fills)} fill{'s' if len(fills) != 1 else ''}, {_fees_text(fills)}"
        )
    return head


def order_dict(order: Order, lock: tuple[str, Decimal] | None) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "status": str(order.status),
        "type": str(order.type),
        "side": str(order.side),
        "symbol": order.symbol,
        "orig_qty": _fmt(order.orig_qty),
        "executed_qty": _fmt(order.executed_qty),
        "price": None if order.price is None else _fmt(order.price),
        "stop_price": None if order.stop_price is None else _fmt(order.stop_price),
        "source": str(order.source),
        "locked": None if lock is None else {"asset": lock[0], "amount": _fmt(lock[1])},
    }


def _source_tag(order: Order) -> str:
    return f"[{order.source}]"


def _ledger_line(row: LedgerRow) -> str:
    text = (
        f"{iso_time(row.time)} {row.kind} {row.wallet} {row.asset} "
        f"free {_signed(row.free_delta)} locked {_signed(row.locked_delta)}"
    )
    return f"{text} {row.note}" if row.note else text


def _signed(value: Decimal) -> str:
    text = fmt_decimal(value)
    return text if value < _ZERO else f"+{text}"


def _position_line(row: PositionRow) -> str:
    return (
        f"{row.asset} {_fmt(row.quantity)} qty, avg {_fmt(row.avg_cost)}, "
        f"last {_fmt(row.last_price)}, value {_usd(row.value)} USDT, "
        f"unrealised {_usd_signed(row.unrealized)} USDT, realised {_usd(row.realized)} USDT"
    )


def _upper(symbol: str | None) -> str | None:
    return None if symbol is None else symbol.upper()


def _base_of(symbol: str) -> str:
    for quote in QUOTE_ASSETS:
        if symbol.endswith(quote):
            return symbol[: -len(quote)]
    return symbol


class TradingTools:
    def __init__(
        self,
        trading: Trading,
        wallets: WalletService,
        live_futures: FuturesLive | None = None,
        algos: AlgoService | None = None,
        margin_orders: MarginOrders | None = None,
    ) -> None:
        self._trading = trading
        self._wallets = wallets
        self._futures = live_futures
        self._algos = algos
        self._margin = margin_orders

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.get_market,
            name="get_market",
            description="Without symbol: the top 20 USDT markets by 24h quote volume (last, 24h "
            "change, high, low, quote volume). With symbol: last price, 24h stats, the last 5 "
            "public trades, the best 5 bids and asks (live stream), filters and fees.",
        )
        server.add_tool(
            self.place_order,
            name="place_order",
            description="Buy or sell on the paper Binance spot account. Size: quantity, quote "
            "(market buy: amount in quote), or percent of the free balance. type: MARKET, LIMIT, "
            "LIMIT_MAKER, STOP_LOSS, STOP_LOSS_LIMIT (inferred when omitted). stop with "
            "take_profit places an OCO. Fills against the live order book. On the first order "
            "for a symbol the call waits up to 8 s for the first order book from Binance before "
            "it places the order, so a cold start can take a few seconds.",
        )
        server.add_tool(
            self.set_position_tpsl,
            name="set_position_tpsl",
            description="Futures only: attach a take profit and a stop loss to an open live "
            "position (take_profit and stop_loss are trigger prices; either or both). Each is a "
            "closePosition order that closes the whole leg; when one triggers the other is "
            "cancelled. A new call replaces the earlier pair on that leg. position_side BOTH in "
            "one-way mode, LONG or SHORT in hedge.",
        )
        server.add_tool(
            self.place_order_list,
            name="place_order_list",
            description="Spot OTO or OTOCO. The working order (LIMIT or LIMIT_MAKER) is placed "
            "now; "
            "its pending orders are placed only when it is fully filled. OTO: one pending order "
            "(pending_type). OTOCO: a pending OCO pair (pending_above_* and pending_below_*: "
            "above LIMIT_MAKER, TAKE_PROFIT(_LIMIT) or STOP_LOSS(_LIMIT); below STOP_LOSS(_LIMIT) "
            "or TAKE_PROFIT(_LIMIT)). Both pending legs share pending_quantity and are on the "
            "opposite side. Cancelling the working order cancels the list. For a plain OCO use "
            "place_order with take_profit.",
        )
        server.add_tool(
            self.cancel_order,
            name="cancel_order",
            description="Cancel one order by order_id (its OCO partner too), or all=true with "
            "an optional symbol. Says what was cancelled and what funds were released.",
        )
        server.add_tool(
            self.place_algo_order,
            name="place_algo_order",
            description="A TWAP or VP algo order on spot or futures (market=spot|futures). TWAP "
            "(kind=TWAP) sends one slice a minute over duration_s (300 to 86400 s), each an IOC "
            "at limit_price or a market order; a slice that does not fill carries over, and the "
            "rest expires at the end. VP (kind=VP, urgency LOW, MEDIUM or HIGH) sends each minute "
            "a share of the last minute's traded volume (5%, 10% or 20%) as an IOC at the touch "
            "(mid for MEDIUM). Limits: quantity must be above minQty per minute (TWAP); futures "
            "TWAP notional above 1,000 USDT, futures VP above 10,000, spot VP at least 1,000. The "
            "result shows the status (WORKING, FINISHED, CANCELLED, EXPIRED), the executed "
            "quantity and the average price.",
        )
        server.add_tool(
            self.cancel_algo_order,
            name="cancel_algo_order",
            description="Cancel a working TWAP or VP algo order by algo_id. Its open slice is "
            "cancelled; what filled is kept.",
        )
        server.add_tool(
            self.get_orders,
            name="get_orders",
            description="status: open, history (closed orders and paused-matching events) or "
            "trades (fills). Filter by symbol. Newest first, paged by limit and offset.",
        )
        server.add_tool(
            self.get_wallet,
            name="get_wallet",
            description="Spot or futures wallet: free and locked per asset with value in USDT. "
            "history=true adds the last 20 ledger lines.",
        )
        server.add_tool(
            self.transfer,
            name="transfer",
            description="Move free funds of an asset between the spot and futures wallets, or "
            "between spot and the margin wallet (F28). Locked funds cannot move.",
        )

    @reports_failures
    async def get_market(self, symbol: str | None = None) -> CallToolResult:
        with tool_errors():
            if symbol is None:
                top = await self._trading.top_markets()
                lines = ["top 20 USDT markets by 24h quote volume"]
                lines += [_ticker_line(t) for t in top] or ["no ticker data yet; try again"]
                return _text("\n".join(lines), {"markets": [_ticker_dict(t) for t in top]})
            view = await self._trading.market(symbol.upper())
        info = view.info
        lines = [
            f"{info.symbol} {info.status}; last {_fmt(view.last_price)}; stream {view.stream}",
            f"tick {_fmt(info.price_filter.tick_size)}, step {_fmt(info.lot_size.step_size)}, "
            f"min qty {_fmt(info.lot_size.min_qty)}"
            + (
                f", min notional {_fmt(info.notional.min_notional)} {info.quote_asset}"
                if info.notional is not None
                else ""
            ),
            f"fees maker {_fmt(view.fees.maker)}, taker {_fmt(view.fees.taker)}",
        ]
        if view.ticker is not None:
            lines.append(_stats_line(view.ticker))
        if view.has_book:
            lines.append("bids " + " | ".join(f"{_fmt(p)} x {_fmt(q)}" for p, q in view.bids))
            lines.append("asks " + " | ".join(f"{_fmt(p)} x {_fmt(q)}" for p, q in view.asks))
        else:
            lines.append("no order book yet; try again in a moment")
        if view.trades:
            lines.append("last trades:")
            lines += [
                f"trade {iso_time(t.time)} {t.taker_side} {_fmt(t.qty)} @ {_fmt(t.price)}"
                for t in view.trades
            ]
        structured = {
            "symbol": info.symbol,
            "status": info.status,
            "last_price": None if view.last_price is None else _fmt(view.last_price),
            "ticker": None if view.ticker is None else _ticker_dict(view.ticker),
            "bids": [[_fmt(p), _fmt(q)] for p, q in view.bids],
            "asks": [[_fmt(p), _fmt(q)] for p, q in view.asks],
            "trades": [
                {
                    "time": iso_time(t.time),
                    "side": str(t.taker_side),
                    "qty": _fmt(t.qty),
                    "price": _fmt(t.price),
                }
                for t in view.trades
            ],
        }
        return _text("\n".join(lines), structured)

    @reports_failures
    async def place_order(
        self,
        symbol: str,
        side: str,
        type: str | None = None,
        quantity: str | None = None,
        quote: str | None = None,
        percent: str | None = None,
        price: str | None = None,
        stop: str | None = None,
        take_profit: str | None = None,
        trailing_bips: int | None = None,
        tif: str | None = None,
        agent_id: str | None = None,
        market: str = "spot",
        reduce_only: bool = False,
        position_side: str = "BOTH",
        stop_loss: str | None = None,
        callback_rate: str | None = None,
        close_position: bool = False,
        good_till_date: int | None = None,
    ) -> CallToolResult:
        with tool_errors():
            if futures.check_market(market) == "margin":
                futures.refuse_agent(agent_id)
                if percent is not None or trailing_bips is not None:
                    raise shape_error(
                        "percent", "margin orders take quantity or quote, price and stop"
                    )
                request = margin.build_request(
                    symbol,
                    side,
                    type,
                    _dec("quantity", quantity),
                    _dec("quote", quote),
                    _dec("price", price),
                    _dec("stop", stop),
                    tif,
                )
                placed = await margin.service(self._margin).place(request)
                return _text(
                    f"margin order {placed.order_id} {placed.symbol} {placed.side} "
                    f"{placed.type} {placed.status}",
                    order_dict(placed, None),
                )
            if futures.check_market(market) == "futures":
                if quote is not None or percent is not None or trailing_bips is not None:
                    raise shape_error("quote", "futures orders take quantity, price and stop")
                futures.refuse_agent(agent_id)
                request = futures.build_request(
                    symbol,
                    side,
                    type,
                    _dec("quantity", quantity),
                    _dec("price", price),
                    _dec("stop", stop),
                    tif,
                    reduce_only,
                    position_side,
                    close_position=close_position,
                    good_till_date=good_till_date,
                    take_profit=_dec("take_profit", take_profit),
                    stop_loss=_dec("stop_loss", stop_loss),
                    callback_rate=_dec("callback_rate", callback_rate),
                )
                order = await futures.place_manual(futures.service(self._futures), request)
                return _text(futures.order_text(order), order_dict(order, None))
            if stop_loss is not None or callback_rate is not None or close_position:
                raise shape_error(
                    "market", "stop_loss, callback_rate and close_position are futures only"
                )
            if good_till_date is not None:
                raise shape_error("good_till_date", "good_till_date is futures only")
            if reduce_only or position_side != "BOTH":
                raise shape_error("reduce_only", "reduce_only and position_side are futures only")
            args = PlaceArgs(
                symbol=symbol.upper(),
                side=parse_member(Side, "side", side),
                type=parse_optional(OrderType, "type", type),
                quantity=_dec("quantity", quantity),
                quote=_dec("quote", quote),
                percent=_dec("percent", percent),
                price=_dec("price", price),
                stop=_dec("stop", stop),
                take_profit=_dec("take_profit", take_profit),
                trailing_bips=trailing_bips,
                tif=parse_optional(TimeInForce, "tif", tif),
                source=OrderSource.LLM,
                agent_id=agent_id,
            )
            orders = await self._trading.place(args)
        return self._order_result(orders)

    @reports_failures
    async def set_position_tpsl(
        self,
        symbol: str,
        position_side: str = "BOTH",
        take_profit: str | None = None,
        stop_loss: str | None = None,
    ) -> CallToolResult:
        """Attach a take profit and a stop loss to the open live futures position (closePosition
        orders, each cancelling the other when it triggers). Replaces the pair set before."""
        with tool_errors():
            orders = futures.set_position_stops(
                futures.service(self._futures),
                symbol,
                position_side,
                _dec("take_profit", take_profit),
                _dec("stop_loss", stop_loss),
            )
        rows = [order_dict(o, None) for o in orders]
        lines = [futures.order_text(o) for o in orders]
        text = "\n".join(lines) or "no stops placed"
        return _text(text, {"orders": rows})

    @reports_failures
    async def place_algo_order(
        self,
        symbol: str,
        side: str,
        kind: str,
        quantity: str,
        duration_s: int,
        market: str = "spot",
        urgency: str | None = None,
        limit_price: str | None = None,
        reduce_only: bool = False,
        position_side: str = "BOTH",
    ) -> CallToolResult:
        with tool_errors():
            service = self._algo_service()
            req = request_from_mapping(
                {
                    "kind": kind,
                    "side": side,
                    "quantity": quantity,
                    "duration_s": duration_s,
                    "urgency": urgency,
                    "limit_price": limit_price,
                    "reduce_only": reduce_only,
                    "position_side": position_side,
                },
                symbol.upper(),
                futures.check_market(market) == "futures",
            )
            state = await service.place(req)
        data = view(state)
        return _text(_algo_line(data), data)

    @reports_failures
    async def cancel_algo_order(self, algo_id: int) -> CallToolResult:
        with tool_errors():
            state = await self._algo_service().cancel(algo_id)
        data = view(state)
        return _text(_algo_line(data), data)

    def _algo_service(self) -> AlgoService:
        if self._algos is None:
            raise ToolFailure(unavailable().info)
        return self._algos

    @reports_failures
    async def place_order_list(
        self,
        symbol: str,
        side: str,
        list_type: str,
        working_quantity: str | None = None,
        working_price: str | None = None,
        working_type: str = "LIMIT",
        tif: str | None = None,
        pending_quantity: str | None = None,
        pending_type: str | None = None,
        pending_price: str | None = None,
        pending_stop: str | None = None,
        pending_above_type: str | None = None,
        pending_above_price: str | None = None,
        pending_above_stop: str | None = None,
        pending_below_type: str | None = None,
        pending_below_price: str | None = None,
        pending_below_stop: str | None = None,
        agent_id: str | None = None,
    ) -> CallToolResult:
        with tool_errors():
            kind = list_type.upper()
            qty = _dec("pending_quantity", pending_quantity)
            if kind == "OTO":
                pending = (_pending_leg("pending", pending_type, pending_price, pending_stop, qty),)
            elif kind == "OTOCO":
                above = _pending_leg(
                    "pending_above",
                    pending_above_type,
                    pending_above_price,
                    pending_above_stop,
                    qty,
                )
                below = _pending_leg(
                    "pending_below",
                    pending_below_type,
                    pending_below_price,
                    pending_below_stop,
                    qty,
                )
                pending = (above, below)
            else:
                raise shape_error("list_type", f"list_type is OTO or OTOCO; got {list_type!r}")
            args = ListArgs(
                symbol=symbol.upper(),
                side=parse_member(Side, "side", side),
                list_type=kind,
                working=LegArgs(
                    type=parse_member(OrderType, "working_type", working_type),
                    quantity=_dec("working_quantity", working_quantity),
                    price=_dec("working_price", working_price),
                ),
                pending=pending,
                tif=parse_optional(TimeInForce, "tif", tif),
                agent_id=agent_id,
            )
            orders = await self._trading.place_list(args)
        return self._order_result(orders)

    @reports_failures
    async def cancel_order(
        self,
        symbol: str | None = None,
        order_id: int | None = None,
        all: bool = False,
        agent_id: str | None = None,
        market: str = "spot",
    ) -> CallToolResult:
        with tool_errors():
            if futures.check_market(market) == "margin":
                futures.refuse_agent(agent_id)
                if order_id is None:
                    raise shape_error("order_id", "margin: give order_id")
                canceled_margin = await margin.service(self._margin).cancel(order_id)
                text = f"canceled margin order {canceled_margin.order_id}"
                return _text(text, {"canceled": [order_id]})
            if futures.check_market(market) == "futures":
                futures.refuse_agent(agent_id)
                if order_id is None:
                    raise shape_error("order_id", "futures: give order_id")
                canceled = await futures.service(self._futures).cancel(
                    futures.FUTURES_OWNER, order_id
                )
                return _text(f"canceled {futures.order_text(canceled)}", {"canceled": [order_id]})
            if order_id is not None:
                result = await self._trading.cancel(order_id, agent_id)
            elif all:
                sym = None if symbol is None else symbol.upper()
                result = await self._trading.cancel_all(sym, agent_id)
            else:
                raise ToolFailure(shape_error("order_id", "give order_id, or all=true").info)
        if not result.orders:
            return _text("no open orders to cancel", {"canceled": []})
        lines = [f"canceled order {o.order_id} {o.symbol} {o.side} {o.type}" for o in result.orders]
        released = ", ".join(f"{_fmt(v)} {a}" for a, v in sorted(result.released.items()))
        lines.append(f"released {released}" if released else "released nothing")
        structured = {"canceled": [o.order_id for o in result.orders]}
        return _text("\n".join(lines), structured)

    @reports_failures
    async def get_orders(
        self,
        status: str = "open",
        symbol: str | None = None,
        limit: int = 20,
        offset: int = 0,
        agent_id: str | None = None,
        market: str = "spot",
    ) -> CallToolResult:
        with tool_errors():
            if futures.check_market(market) == "margin":
                futures.refuse_agent(agent_id)
                if status not in ("open", "history"):
                    raise shape_error("status", "margin orders: status open or history")
                listed_margin = margin.listed(
                    margin.service(self._margin),
                    status,
                    None if symbol is None else symbol.upper(),
                )
                lines_margin = [
                    f"margin order {o.order_id} {o.symbol} {o.side} {o.type} {o.status}"
                    for o in listed_margin[:PAGE_MAX]
                ]
                text_margin = "\n".join(lines_margin) or f"no {status} margin orders"
                return _text(text_margin, {"orders": len(listed_margin)})
            if futures.check_market(market) == "futures":
                if status not in ("open", "history"):
                    raise shape_error("status", "futures orders: status open or history")
                listed = futures.open_or_closed(
                    futures.service(self._futures),
                    status,
                    None if symbol is None else symbol.upper(),
                )
                lines = [futures.order_text(o) for o in listed[:PAGE_MAX]]
                text = "\n".join(lines) or f"no {status} futures orders"
                return _text(text, {"orders": len(listed)})
            if status not in ORDER_STATUSES:
                raise ToolFailure(shape_error("status", "status: open, history or trades").info)
            size = max(1, min(limit, PAGE_MAX))
            sym = None if symbol is None else symbol.upper()
            if status == "trades":
                fills = await self._trading.fills(sym, size, offset, agent_id)
                lines = [
                    f"trade {f.trade_id} order {f.order_id} {f.side} {f.symbol} "
                    f"{_fmt(f.qty)} @ {_fmt(f.price)} fee {_fmt(f.commission)} "
                    f"{f.commission_asset}"
                    for f in fills
                ]
                return _text("\n".join(lines) or "no trades", {"trades": len(fills)})
            orders = await self._trading.orders(status, sym, size, offset, agent_id)
            lines = [self._history_line(o) for o in orders]
            if status == "history" and offset == 0:
                for event in await self._trading.events():
                    lines.insert(0, f"{iso_time(event.time)} {event.kind} {event.detail}")
            structured = {"orders": [order_dict(o, None) for o in orders]}
            return _text("\n".join(lines) or f"no {status} orders", structured)

    async def spot_positions(self, symbol: str | None = None) -> CallToolResult:
        """The spot assets held (the symbol's base asset when given), with value and P&L."""
        with tool_errors():
            rows = await self._trading.positions()
        if symbol is not None:
            rows = [r for r in rows if _base_of(symbol) == r.asset]
        if not rows:
            return _text("no positions", {"positions": []})
        lines = [_position_line(r) for r in rows]
        value = sum((r.value for r in rows if r.value is not None), _ZERO)
        unreal = sum((r.unrealized for r in rows if r.unrealized is not None), _ZERO)
        lines.append(f"total value {_usd(value)} USDT, unrealised {_usd_signed(unreal)} USDT")
        structured = {"positions": [_fmt(r.quantity) for r in rows]}
        return _text("\n".join(lines), structured)

    @reports_failures
    async def get_wallet(self, wallet: str = "spot", history: bool = False) -> CallToolResult:
        with tool_errors():
            kind = parse_member(WalletKind, "wallet", wallet)
            balances = await self._wallets.balances(kind)
            ledger = await self._wallets.ledger(kind, HISTORY_LINES, 0) if history else []
        lines = [f"{kind} wallet"]
        total = _ZERO
        for b in balances:
            value = self._trading.value_price(b.asset)
            worth = None if value is None else b.total * value
            total += worth or _ZERO
            tail = "" if worth is None else f" (about {_usd(worth)} USDT)"
            lines.append(f"{b.asset} free {_fmt(b.free)} locked {_fmt(b.locked)}{tail}")
        if not balances:
            lines.append("no balances")
        lines.insert(1, f"total about {_usd(total)} USDT")
        if history:
            lines.append("ledger:")
            lines.extend(_ledger_line(r) for r in ledger)
        structured = {"wallet": str(kind), "balances": [b.asset for b in balances]}
        return _text("\n".join(lines), structured)

    @reports_failures
    async def transfer(self, asset: str, amount: str, from_: str, to: str) -> CallToolResult:
        with tool_errors():
            value = _dec("amount", amount)
            if value is None or value <= _ZERO:
                raise ToolFailure(shape_error("amount", "amount must be greater than 0").info)
            source = parse_member(WalletKind, "from", from_)
            target = parse_member(WalletKind, "to", to)
            await self._wallets.transfer(asset.upper(), value, source, target)
            spot = await self._wallets.balances(WalletKind.SPOT)
            futures = await self._wallets.balances(WalletKind.FUTURES)
            margin_free = ""
            if WalletKind.MARGIN in (source, target):
                held = await self._wallets.balances(WalletKind.MARGIN)
                margin_free = f", margin {_asset_free(held, asset)}"
        text = (
            f"transferred {fmt_decimal(value)} {asset.upper()} {source} -> {target}; "
            f"spot {_asset_free(spot, asset)}, futures {_asset_free(futures, asset)}{margin_free}"
        )
        return _text(text, {"asset": asset.upper(), "amount": fmt_decimal(value)})

    def _history_line(self, order: Order) -> str:
        lock = self._trading.lock_of(order.order_id)
        fills = self._trading.fills_of(order.order_id)
        return f"{order_line(order, lock, fills)} {_source_tag(order)}"

    def _order_result(self, orders: list[Order]) -> CallToolResult:
        lines: list[str] = []
        rows: list[dict[str, Any]] = []
        for order in orders:
            lock = self._trading.lock_of(order.order_id)
            fills = self._trading.fills_of(order.order_id)
            lines.append(f"{order_line(order, lock, fills)} {_source_tag(order)}")
            rows.append(order_dict(order, lock))
        filled_buys = [o for o in orders if o.side == Side.BUY and o.executed_qty > _ZERO]
        if filled_buys:
            held = self._trading.sellable(filled_buys[0].symbol)
            if held is not None and held[2] > _ZERO:
                asset, free, valid = held
                lines.append(
                    f"now free: {_fmt(free)} {asset}; to sell all of it use quantity {_fmt(valid)}"
                    " (rounded down to the step) or percent=100"
                )
        return _text("\n".join(lines), {"orders": rows})


def _pending_leg(
    name: str,
    kind: str | None,
    price: str | None,
    stop: str | None,
    quantity: Decimal | None,
) -> LegArgs:
    if kind is None:
        raise shape_error(f"{name}_type", f"{name} needs a type")
    return LegArgs(
        type=parse_member(OrderType, f"{name}_type", kind),
        quantity=quantity,
        price=_dec(f"{name}_price", price),
        stop=_dec(f"{name}_stop", stop),
    )


def _asset_free(balances: list[Any], asset: str) -> str:
    for b in balances:
        if b.asset == asset.upper():
            return f"{asset.upper()} {_fmt(b.free)} free"
    return f"{asset.upper()} 0 free"


def _algo_line(data: dict[str, Any]) -> str:
    return (
        f"algo order {data['algo_id']} {data['symbol']} {data['side']} {data['kind']}: "
        f"{data['status']}, executed {data['executed']} of {data['quantity']}, "
        f"average price {data['average_price'] or 'n/a'}"
    )
