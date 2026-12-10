"""F25 live futures requests shared by the MCP tools and the REST routes: the market check, the
order request built from the person's or the LLM's fields, the open and closed orders, and the
live settings of a symbol. The owner is the person's manual futures account."""

from decimal import Decimal
from typing import Any

from papertrading.application.futures_matching import FuturesLive, FuturesMatching
from papertrading.application.parsing import parse_member, parse_optional
from papertrading.domain.errors import (
    DomainError,
    ErrorInfo,
    fmt_decimal,
    not_required_error,
    shape_error,
)
from papertrading.domain.exchange.funding_clock import FUNDING_EVERY_MS
from papertrading.domain.exchange.futures import (
    FuturesPosition,
    MarginMode,
    PositionMode,
    PositionSide,
)
from papertrading.domain.models import (
    STOP_TYPES,
    Order,
    OrderRequest,
    OrderSource,
    OrderType,
    Side,
    TimeInForce,
)

FUTURES_OWNER = "manual"
MARKETS = ("spot", "futures", "margin")
TRIGGERS = ("LAST", "MARK")
_LIMIT_TYPES = frozenset({OrderType.LIMIT, OrderType.LIMIT_MAKER, OrderType.STOP_LOSS_LIMIT})
_TIF_TYPES = frozenset({OrderType.LIMIT, OrderType.STOP_LOSS_LIMIT})


def check_market(market: str) -> str:
    if market not in MARKETS:
        raise shape_error("market", "market must be spot, futures or margin")
    return market


def service(futures: FuturesLive | None) -> FuturesMatching:
    if futures is None:
        raise DomainError(
            ErrorInfo(
                code="futures_unavailable",
                message="Live futures are not configured.",
                hint="start the app with its database",
            )
        )
    return futures.service


def _default_type(price: Decimal | None, stop: Decimal | None) -> OrderType:
    if stop is not None:
        return OrderType.STOP_LOSS_LIMIT if price is not None else OrderType.STOP_LOSS
    return OrderType.LIMIT if price is not None else OrderType.MARKET


TRAILING = "TRAILING_STOP_MARKET"


def _callback_bps(callback_rate: Decimal | None) -> int:
    """callbackRate in percent (0.1 to 20, 0.01 steps) as the trailing delta in basis points."""
    if callback_rate is None:
        raise shape_error("callbackRate", "TRAILING_STOP_MARKET needs callbackRate")
    if not Decimal("0.1") <= callback_rate <= Decimal(20):
        raise shape_error("callbackRate", "callbackRate must be between 0.1 and 20")
    bps = callback_rate * 100
    if bps != bps.to_integral_value():
        raise shape_error("callbackRate", "callbackRate has at most two decimals")
    return int(bps)


def build_request(
    symbol: str,
    side: str,
    kind: str | None,
    quantity: Decimal | None,
    price: Decimal | None,
    stop: Decimal | None,
    tif: str | None,
    reduce_only: bool,
    position_side: str,
    *,
    close_position: bool = False,
    good_till_date: int | None = None,
    take_profit: Decimal | None = None,
    stop_loss: Decimal | None = None,
    callback_rate: Decimal | None = None,
) -> OrderRequest:
    """The futures order of a call. TRAILING_STOP_MARKET is a STOP_MARKET with callbackRate (the
    trailing delta) and an optional activation price (`stop`). take_profit and stop_loss attach a
    TP and an SL to the order (F26)."""
    trailing = kind is not None and kind.upper() == TRAILING
    if callback_rate is not None and not trailing:
        raise not_required_error("callbackRate", "callbackRate needs type TRAILING_STOP_MARKET")
    if quantity is None and not close_position:
        raise shape_error("quantity", "futures orders take a quantity, or closePosition=true")
    if trailing:
        order_type = OrderType.STOP_MARKET
    else:
        order_type = parse_optional(OrderType, "type", kind) or _default_type(price, stop)
    time_in_force = parse_optional(TimeInForce, "tif", tif)
    if time_in_force is None and order_type in _TIF_TYPES:
        time_in_force = TimeInForce.GTC
    return OrderRequest(
        symbol=symbol.upper(),
        side=parse_member(Side, "side", side),
        type=order_type,
        quantity=quantity,
        price=price if order_type in _LIMIT_TYPES or price is not None else None,
        stop_price=stop if order_type in STOP_TYPES else None,
        trailing_delta=_callback_bps(callback_rate) if trailing else None,
        time_in_force=time_in_force,
        source=OrderSource.LLM,
        reduce_only=reduce_only,
        position_side=position_side.upper(),
        close_position=close_position,
        good_till_date=good_till_date,
        attached_take_profit=take_profit,
        attached_stop_loss=stop_loss,
    )


def set_position_stops(
    futures: FuturesMatching,
    symbol: str,
    position_side: str,
    take_profit: Decimal | None,
    stop_loss: Decimal | None,
) -> list[Order]:
    """A live futures position's take profit and stop loss (F26), as closePosition orders."""
    side = parse_member(PositionSide, "position_side", position_side.upper())
    return futures.set_position_stops(FUTURES_OWNER, symbol.upper(), side, take_profit, stop_loss)


def closing_request(
    position: FuturesPosition, one_way: bool, source: OrderSource, source_id: str
) -> OrderRequest:
    """The reduce-only market order that closes a leg (a session's or a run's close)."""
    return OrderRequest(
        symbol=position.symbol,
        side=Side.SELL if position.size > 0 else Side.BUY,
        type=OrderType.MARKET,
        quantity=abs(position.size),
        reduce_only=True,
        position_side="BOTH" if one_way else position.side.value,
        source=source,
        source_id=source_id,
    )


def open_or_closed(futures: FuturesMatching, status: str, symbol: str | None) -> list[Order]:
    account = futures.account(FUTURES_OWNER)
    if status == "open":
        return account.open_orders(symbol)
    return [o for o in account.history() if symbol is None or o.symbol == symbol]


def apply_live_mode(
    futures: FuturesMatching,
    symbol: str,
    leverage: int | None,
    margin_mode: str | None,
    position_mode: str | None,
    trigger_price_type: str | None,
) -> dict[str, Any]:
    """Apply the given live settings of `symbol` (None leaves one as it is) and return them."""
    if leverage is not None:
        futures.set_leverage(FUTURES_OWNER, symbol, leverage)
    if trigger_price_type is not None:
        trigger = trigger_price_type.upper()
        if trigger not in TRIGGERS:
            raise shape_error("trigger_price_type", "trigger_price_type must be LAST or MARK")
        futures.set_trigger_price_type(FUTURES_OWNER, symbol, trigger)
    if margin_mode is not None:
        mode = parse_member(MarginMode, "margin_mode", margin_mode)
        futures.set_margin_mode(FUTURES_OWNER, symbol, mode)
    if position_mode is not None:
        mode_position = parse_member(PositionMode, "position_mode", position_mode)
        futures.set_position_mode(FUTURES_OWNER, mode_position)
    return live_settings(futures, symbol)


def live_settings(futures: FuturesMatching, symbol: str) -> dict[str, Any]:
    """The live settings of `symbol`, and the bracket's max leverage for the current notional
    (the open size at the last mark; the first bracket when flat)."""
    account = futures.account(FUTURES_OWNER)
    mark = futures.mark(symbol) or Decimal(0)
    notional = abs(account.net_size(symbol)) * mark
    return {
        "symbol": symbol,
        "leverage": account.leverage(symbol),
        "margin_mode": account.margin_mode(symbol).value,
        "position_mode": account.position_mode.value,
        "trigger_price_type": account.trigger_price_type(symbol),
        "bracket_max_leverage": account.table(symbol).bracket_for(notional).max_leverage,
        "notional": fmt_decimal(notional),
    }


async def place_manual(futures: FuturesMatching, request: OrderRequest) -> Order:
    """Place a manual futures order: the futures wallet's free cash moves into the manual account
    first, so the order draws on the money the person transferred in."""
    futures.fund_free(FUTURES_OWNER)
    return await futures.place(FUTURES_OWNER, request)


def mark_out(futures: FuturesMatching, symbol: str) -> dict[str, Any]:
    """The last mark and funding rate seen on the mark stream, and the next funding time (UTC
    00:00, 08:00, 16:00). The index price is not streamed, so it is null."""
    mark = futures.mark(symbol)
    rate = futures.funding_rate(symbol)
    now = futures.now()
    next_time = (now // FUNDING_EVERY_MS + 1) * FUNDING_EVERY_MS
    return {
        "symbol": symbol,
        "mark": None if mark is None else fmt_decimal(mark),
        "index": None,
        "funding_rate": None if rate is None else fmt_decimal(rate),
        "next_funding_time": next_time,
    }


def funding_out(futures: FuturesMatching, symbol: str | None) -> list[dict[str, Any]]:
    """The owner's funding charges that moved cash, newest first. amount is the account's flow:
    negative when it paid."""
    rows = [r for r in futures.fundings(FUTURES_OWNER) if symbol is None or r.symbol == symbol]
    return [
        {
            "time": r.time,
            "symbol": r.symbol,
            "rate": fmt_decimal(r.rate),
            "mark": fmt_decimal(r.mark),
            "amount": fmt_decimal(r.amount),
        }
        for r in reversed(rows)
    ]


def account_out(futures: FuturesMatching) -> dict[str, Any]:
    summary = futures.summary(FUTURES_OWNER)
    return {
        "asset": summary.asset,
        "wallet_balance": fmt_decimal(summary.wallet_balance),
        "available": fmt_decimal(summary.available),
        "margin_used": fmt_decimal(summary.margin_used),
        "unrealised_pnl": fmt_decimal(summary.unrealised),
        "margin_ratio": fmt_decimal(summary.margin_ratio),
    }
