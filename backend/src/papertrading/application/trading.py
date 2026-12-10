"""Paper orders, fills and positions: the use cases behind MCP and REST (U17, U18)."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from papertrading.application.agents import AgentService
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import AccountEventRow, StreamState, Ticker
from papertrading.application.tickers import TickerService
from papertrading.domain.errors import (
    DomainError,
    ErrorInfo,
    no_market_data_error,
    shape_error,
    unknown_symbol_error,
)
from papertrading.domain.exchange.book import Level, OrderBook, PublicTrade
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.positions import build_positions
from papertrading.domain.exchange.rules import qty_for_percent, round_qty
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import (
    LIMIT_TYPES,
    Candle,
    Fill,
    Order,
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

QUOTE_ASSETS = frozenset({"USDT", "USDC", "BUSD", "FDUSD"})
VALUE_QUOTE = "USDT"
_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
_OPEN = (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)
_BOOK_WAIT_S = 8.0
_BOOK_POLL_S = 0.1
HOLD_MS = 5 * 60_000
TRADE_WINDOW_MS = 5 * 60_000
TRADE_LOG_MAX = 10_000


@dataclass(frozen=True, slots=True)
class PlaceArgs:
    symbol: str
    side: Side
    type: OrderType | None = None
    quantity: Decimal | None = None
    quote: Decimal | None = None
    percent: Decimal | None = None
    price: Decimal | None = None
    stop: Decimal | None = None
    take_profit: Decimal | None = None
    trailing_bips: int | None = None
    tif: TimeInForce | None = None
    source: OrderSource = OrderSource.LLM
    source_id: str | None = None
    client_order_id: str | None = None
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class LegArgs:
    """One order of a list: its type, price, stop and quantity (F26 A1)."""

    type: OrderType
    quantity: Decimal | None = None
    price: Decimal | None = None
    stop: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ListArgs:
    """An OTO (`list_type` "OTO": one pending leg) or OTOCO ("OTOCO": a pending OCO pair)."""

    symbol: str
    side: Side
    list_type: str
    working: LegArgs
    pending: tuple[LegArgs, ...]
    tif: TimeInForce | None = None
    source: OrderSource = OrderSource.LLM
    source_id: str | None = None
    agent_id: str | None = None


@dataclass(frozen=True, slots=True)
class PositionRow:
    asset: str
    quantity: Decimal
    avg_cost: Decimal | None
    last_price: Decimal | None
    value: Decimal | None
    unrealized: Decimal | None
    realized: Decimal


@dataclass(frozen=True, slots=True)
class Cancelled:
    orders: list[Order]
    released: dict[str, Decimal]


@dataclass(frozen=True, slots=True)
class MarketView:
    info: SymbolInfo
    fees: FeeSchedule
    last_price: Decimal | None
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]
    has_book: bool
    stream: StreamState
    ticker: Ticker | None
    trades: tuple[PublicTrade, ...]


async def _wait_for_book(
    read: Callable[[], OrderBook | None], wait_s: float = _BOOK_WAIT_S
) -> OrderBook | None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    book = read()
    while book is None and loop.time() < deadline:
        await asyncio.sleep(_BOOK_POLL_S)
        book = read()
    return book


def _top(book: OrderBook, levels: int) -> OrderBook:
    return OrderBook(book.symbol, book.time, book.bids[:levels], book.asks[:levels])


def _needs_tif(order_type: OrderType) -> bool:
    return order_type in LIMIT_TYPES and order_type is not OrderType.LIMIT_MAKER


def _infer_type(args: PlaceArgs) -> OrderType:
    if args.stop is not None:
        return OrderType.STOP_LOSS_LIMIT if args.price is not None else OrderType.STOP_LOSS
    if args.price is not None:
        return OrderType.LIMIT
    return OrderType.MARKET


@dataclass(frozen=True, slots=True)
class BookState:
    """The live book top, the last price, the stream state and the trades of the last 5 minutes."""

    book: OrderBook | None
    last_price: Decimal | None
    stream: StreamState
    trades: tuple[PublicTrade, ...]


class Trading:
    def __init__(
        self,
        book: PaperBook,
        tickers: TickerService | None = None,
        agents: AgentService | None = None,
    ) -> None:
        self._book = book
        self._tickers = tickers
        self._agents = agents
        self._trade_log: dict[str, deque[PublicTrade]] = {}
        self._held: dict[str, int] = {}
        self._logging = False

    async def place(self, args: PlaceArgs) -> list[Order]:
        await self._book.ensure_started()
        _no_spot_gtd(args.tif)
        info = self._info(args.symbol)
        if args.agent_id is not None:
            return await self._place_for_agent(args, info)
        live = self._book.live
        watching = live.latest_book(args.symbol) is None and live.last_price(args.symbol) is None
        if watching:
            await live.watch(args.symbol)
            await _wait_for_book(lambda: live.latest_book(args.symbol))
        try:
            if args.take_profit is not None:
                return list(await self._place_oco(args, info))
            order_type = args.type or _infer_type(args)
            req = self._request(args, info, order_type)
            return [await live.place(req)]
        finally:
            if watching:
                await live.unwatch(args.symbol)

    async def place_list(self, args: ListArgs) -> list[Order]:
        """Place an OTO or OTOCO: the working order now, the pending legs when it fills."""
        await self._book.ensure_started()
        _no_spot_gtd(args.tif)
        info = self._info(args.symbol)
        working, pending = self._list_requests(args, info)
        if args.agent_id is not None:
            agents = self._agent_service()
            return list(await agents.place_list(args.agent_id, working, pending))
        live = self._book.live
        watching = live.latest_book(info.symbol) is None and live.last_price(info.symbol) is None
        if watching:
            await live.watch(info.symbol)
            await _wait_for_book(lambda: live.latest_book(info.symbol))
        try:
            return list(await live.place_list(working, pending))
        finally:
            if watching:
                await live.unwatch(info.symbol)

    async def cancel(self, order_id: int, agent_id: str | None = None) -> Cancelled:
        await self._book.ensure_started()
        if agent_id is not None:
            order, released = await self._agent_service().cancel(agent_id, order_id)
            return Cancelled([order], released)
        return await self._cancel_targets([order_id])

    async def cancel_all(self, symbol: str | None, agent_id: str | None = None) -> Cancelled:
        await self._book.ensure_started()
        if agent_id is not None:
            return await self._cancel_agent_all(agent_id, symbol)
        targets = [o.order_id for o in self._book.account.open_orders(symbol)]
        return await self._cancel_targets(targets)

    async def orders(
        self,
        status: str,
        symbol: str | None,
        limit: int,
        offset: int,
        agent_id: str | None = None,
    ) -> list[Order]:
        await self._book.ensure_started()
        if agent_id is not None:
            return await self._agent_service().orders(agent_id, status, symbol, limit, offset)
        if status == "history":
            found = [o for o in self._book.account.history() if _match(o, symbol)]
        else:
            found = [o for o in self._book.account.open_orders(symbol)]
        found.sort(key=lambda o: o.order_id, reverse=True)
        return found[offset : offset + limit]

    async def fills(
        self, symbol: str | None, limit: int, offset: int, agent_id: str | None = None
    ) -> list[Fill]:
        await self._book.ensure_started()
        if agent_id is not None:
            return await self._agent_service().fills(agent_id, symbol, limit, offset)
        found = [f for f in self._book.account.fills() if symbol is None or f.symbol == symbol]
        found.reverse()
        return found[offset : offset + limit]

    async def order(self, order_id: int) -> Order:
        await self._book.ensure_started()
        return self._book.account.order(order_id)

    def sellable(self, symbol: str) -> tuple[str, Decimal, Decimal] | None:
        """The base asset, its free amount, and that amount rounded down to the lot step."""
        info = self._book.symbols.get(symbol)
        if info is None:
            return None
        free = self._book.wallets.spot.balance(info.base_asset).free
        return info.base_asset, free, round_qty(free, info.lot_size)

    def lock_of(self, order_id: int) -> tuple[str, Decimal] | None:
        return self._book.account.lock_of(order_id)

    def fills_of(self, order_id: int) -> list[Fill]:
        return [f for f in self._book.account.fills() if f.order_id == order_id]

    async def events(self) -> list[AccountEventRow]:
        await self._book.ensure_started()
        return self._book.events()

    async def positions(self) -> list[PositionRow]:
        await self._book.ensure_started()
        book = self._book
        states = build_positions(book.account.fills(), book.symbols)
        rows: list[PositionRow] = []
        for balance in book.wallets.spot.balances():
            asset = balance.asset
            if asset in QUOTE_ASSETS:
                continue
            quantity = balance.total
            state = states.get(asset)
            avg = state.avg_cost if state is not None and state.avg_cost > _ZERO else None
            last = self.value_price(asset)
            value = None if last is None else quantity * last
            unrealized = None if avg is None or last is None else (last - avg) * quantity
            realized = _ZERO if state is None else state.realized
            rows.append(PositionRow(asset, quantity, avg, last, value, unrealized, realized))
        return rows

    async def listing(self) -> list[str]:
        await self._book.ensure_started()
        return sorted(s for s, info in self._book.symbols.items() if info.status == "TRADING")

    async def market(self, symbol: str, levels: int = 5) -> MarketView:
        """The filters, fees, last price, 24h ticker, the last 5 public trades (from the stream
        when it delivered any, else REST) and the top `levels` per side. Subscribes to the stream
        for up to 8 s when no book has arrived yet, then releases it again."""
        await self._book.ensure_started()
        info = self._info(symbol)
        live = self._book.live
        await live.watch(symbol)
        try:
            book = await _wait_for_book(lambda: live.latest_book(symbol))
            state = live.status(symbol).state
            streamed = tuple(live.recent_trades(symbol))
        finally:
            await live.unwatch(symbol)
        ticker: Ticker | None = None
        trades = streamed
        if self._tickers is not None:
            ticker = await self._tickers.ticker(symbol)
            if not trades:
                trades = tuple(await self._tickers.trades(symbol, 5))
        return MarketView(
            info=info,
            fees=self._book.fees.get(symbol, FeeSchedule()),
            last_price=live.last_price(symbol),
            bids=book.bids[:levels] if book is not None else (),
            asks=book.asks[:levels] if book is not None else (),
            has_book=book is not None,
            stream=state,
            ticker=ticker,
            trades=trades,
        )

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        """The filters of a known symbol; raises unknown_symbol otherwise."""
        await self._book.ensure_started()
        return self._info(symbol)

    async def ticker(self, symbol: str) -> Ticker | None:
        """The cached 24h ticker, or None without a ticker source."""
        if self._tickers is None:
            return None
        return await self._tickers.ticker(symbol)

    async def book_state(self, symbol: str, levels: int, wait_s: float, now: int) -> BookState:
        """The book top, last price and the stream's trades of the last 5 minutes. The stream is
        watched for the symbol and kept for `HOLD_MS` after the last call (idle symbols are then
        released here, without a timer). Waits up to `wait_s` for the first book."""
        await self._book.ensure_started()
        self._info(symbol)
        live = self._book.live
        if not self._logging:
            live.add_on_trade(self._log_trade)
            self._logging = True
        if symbol not in self._held:
            await live.watch(symbol)
        self._held[symbol] = now
        for other, used in list(self._held.items()):
            if other != symbol and now - used > HOLD_MS:
                await live.unwatch(other)
                del self._held[other]
        book = await _wait_for_book(lambda: live.latest_book(symbol), wait_s)
        since = now - TRADE_WINDOW_MS
        trades = tuple(t for t in self._trade_log.get(symbol, ()) if t.time >= since)
        return BookState(
            book=None if book is None else _top(book, levels),
            last_price=live.last_price(symbol),
            stream=live.status(symbol).state,
            trades=trades,
        )

    async def tickers(self, symbols: list[str], max_age_ms: int) -> dict[str, Ticker]:
        """Tickers no older than `max_age_ms`, fetched in one call for the stale ones."""
        if self._tickers is None:
            return {}
        return await self._tickers.tickers(symbols, max_age_ms)

    async def release_watches(self) -> None:
        """Release every symbol that book_state holds on the stream."""
        if not self._held:
            return
        live = self._book.live
        for symbol in list(self._held):
            await live.unwatch(symbol)
        self._held.clear()

    def _log_trade(self, trade: PublicTrade) -> None:
        self._trade_log.setdefault(trade.symbol, deque(maxlen=TRADE_LOG_MAX)).append(trade)

    async def top_markets(self) -> list[Ticker]:
        """The top 20 USDT spot markets by 24h quote volume; empty without a ticker source."""
        if self._tickers is None:
            return []
        return await self._tickers.top()

    async def all_tickers(self) -> list[Ticker]:
        """Every 24h ticker the source knows (cached 10 s); empty without a ticker source."""
        if self._tickers is None:
            return []
        return await self._tickers.all()

    async def public_trades(self, symbol: str, limit: int) -> list[PublicTrade]:
        """The most recent public trades of a known symbol, from REST."""
        self._info(symbol)
        if self._tickers is None:
            return []
        return await self._tickers.trades(symbol, limit)

    async def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        """Closed exchange candles of a known symbol; never written to the backtest store."""
        self._info(symbol)
        if self._tickers is None:
            return []
        return await self._tickers.candles(symbol, timeframe, limit)

    def value_price(self, asset: str) -> Decimal | None:
        """The price of one unit of `asset` in USDT, from the last trade of the USDT pair."""
        if asset == VALUE_QUOTE:
            return Decimal("1")
        symbol = f"{asset}{VALUE_QUOTE}"
        if symbol not in self._book.symbols:
            return None
        return self._book.live.last_price(symbol)

    def _info(self, symbol: str) -> SymbolInfo:
        info = self._book.symbols.get(symbol)
        if info is None:
            raise unknown_symbol_error(symbol)
        return info

    async def _place_oco(self, args: PlaceArgs, info: SymbolInfo) -> tuple[Order, Order]:
        above, below = self._oco_legs(args, info)
        return await self._book.live.place_oco(above, below)

    def _oco_legs(self, args: PlaceArgs, info: SymbolInfo) -> tuple[OrderRequest, OrderRequest]:
        if args.stop is None:
            raise shape_error("stop", "an OCO needs both stop and take_profit")
        if args.side is Side.SELL:
            above = self._leg(args, info, OrderType.LIMIT_MAKER, price=args.take_profit)
            below = self._leg(args, info, self._stop_type(args), stop=args.stop, price=args.price)
        else:
            above = self._leg(args, info, self._stop_type(args), stop=args.stop, price=args.price)
            below = self._leg(args, info, OrderType.LIMIT_MAKER, price=args.take_profit)
        return above, below

    async def _place_for_agent(self, args: PlaceArgs, info: SymbolInfo) -> list[Order]:
        """An order of an agent session: the same request, placed on the session's account."""
        agents = self._agent_service()
        agent_id = args.agent_id
        if agent_id is None:
            raise shape_error("agent_id", "give the agent_id of the session")
        if args.take_profit is not None:
            above, below = self._oco_legs(args, info)
            pair = await agents.place_oco(agent_id, above, below)
            return list(pair)
        order_type = args.type or _infer_type(args)
        req = self._request(args, info, order_type)
        return await agents.place(agent_id, req)

    async def _cancel_agent_all(self, agent_id: str, symbol: str | None) -> Cancelled:
        agents = self._agent_service()
        orders: list[Order] = []
        released: dict[str, Decimal] = {}
        for order in await agents.orders(agent_id, "open", symbol, 1_000, 0):
            cancelled, freed = await agents.cancel(agent_id, order.order_id)
            orders.append(cancelled)
            for asset, amount in freed.items():
                released[asset] = released.get(asset, _ZERO) + amount
        return Cancelled(orders, released)

    def _agent_service(self) -> AgentService:
        if self._agents is None:
            raise DomainError(
                ErrorInfo(
                    code="agents_unavailable",
                    message="Agent sessions are not configured.",
                    hint="start the app with its database",
                )
            )
        return self._agents

    def _list_requests(
        self, args: ListArgs, info: SymbolInfo
    ) -> tuple[OrderRequest, tuple[OrderRequest, ...]]:
        expected = {"OTO": 1, "OTOCO": 2}.get(args.list_type)
        if expected is None:
            raise shape_error("list_type", f"list_type is OTO or OTOCO; got {args.list_type}")
        if len(args.pending) != expected:
            raise shape_error("pending", f"an {args.list_type} takes {expected} pending order(s)")
        opposite = Side.SELL if args.side is Side.BUY else Side.BUY
        working = self._list_leg(args, info, args.side, args.working, args.tif)
        pending = tuple(self._list_leg(args, info, opposite, leg, None) for leg in args.pending)
        return working, pending

    def _list_leg(
        self,
        args: ListArgs,
        info: SymbolInfo,
        side: Side,
        leg: LegArgs,
        tif: TimeInForce | None,
    ) -> OrderRequest:
        if tif is None and _needs_tif(leg.type):
            tif = TimeInForce.GTC
        return OrderRequest(
            symbol=info.symbol,
            side=side,
            type=leg.type,
            quantity=leg.quantity,
            price=leg.price,
            stop_price=leg.stop,
            time_in_force=tif,
            source=args.source,
            source_id=args.source_id,
        )

    def _stop_type(self, args: PlaceArgs) -> OrderType:
        return OrderType.STOP_LOSS_LIMIT if args.price is not None else OrderType.STOP_LOSS

    def _leg(
        self,
        args: PlaceArgs,
        info: SymbolInfo,
        order_type: OrderType,
        price: Decimal | None = None,
        stop: Decimal | None = None,
    ) -> OrderRequest:
        quantity = self._quantity(args, info, order_type, price)
        return OrderRequest(
            symbol=info.symbol,
            side=args.side,
            type=order_type,
            quantity=quantity,
            price=price
            if order_type in LIMIT_TYPES or order_type is OrderType.LIMIT_MAKER
            else None,
            stop_price=stop,
            time_in_force=TimeInForce.GTC if _needs_tif(order_type) else None,
            source=args.source,
            source_id=args.source_id,
        )

    def _request(self, args: PlaceArgs, info: SymbolInfo, order_type: OrderType) -> OrderRequest:
        if args.trailing_bips is not None and args.stop is None:
            raise shape_error("trailing_bips", "a trailing stop needs a stop price")
        tif = args.tif
        if tif is None and _needs_tif(order_type):
            tif = TimeInForce.GTC
        quantity, quote = self._sizes(args, info, order_type)
        return OrderRequest(
            symbol=info.symbol,
            side=args.side,
            type=order_type,
            quantity=quantity,
            quote_order_qty=quote,
            price=args.price,
            stop_price=args.stop,
            trailing_delta=args.trailing_bips,
            time_in_force=tif,
            client_order_id=args.client_order_id,
            source=args.source,
            source_id=args.source_id,
        )

    def _quantity(
        self, args: PlaceArgs, info: SymbolInfo, order_type: OrderType, price: Decimal | None
    ) -> Decimal | None:
        if args.percent is None:
            return args.quantity
        quantity, _ = self._sizes(args, info, order_type, price)
        return quantity

    def _sizes(
        self,
        args: PlaceArgs,
        info: SymbolInfo,
        order_type: OrderType,
        price: Decimal | None = None,
    ) -> tuple[Decimal | None, Decimal | None]:
        if args.percent is None:
            return args.quantity, args.quote
        if not (_ZERO <= args.percent <= _HUNDRED):
            raise shape_error("percent", "percent must be between 0 and 100")
        ref = self._reference(
            info.symbol, args.side, args.price if args.price is not None else price
        )
        if args.side is Side.BUY:
            free = self._book.wallets.spot.balance(info.quote_asset).free
            amount = free * args.percent / _HUNDRED
            if order_type is OrderType.MARKET:
                return None, amount
            return qty_for_percent(args.percent, free, Side.BUY, ref, info), None
        free = self._book.wallets.spot.balance(info.base_asset).free
        return qty_for_percent(args.percent, free, Side.SELL, ref, info), None

    def _reference(self, symbol: str, side: Side, price: Decimal | None) -> Decimal:
        if price is not None:
            return price
        book = self._book.live.latest_book(symbol)
        if book is not None:
            best = book.best_ask() if side is Side.BUY else book.best_bid()
            if best is not None:
                return best
        last = self._book.live.last_price(symbol)
        if last is not None:
            return last
        raise no_market_data_error(symbol)

    async def _cancel_targets(self, ids: list[int]) -> Cancelled:
        """Cancel the orders. An OCO leg cancels its sibling too, so a sibling already gone is
        skipped; a single unknown or closed order raises Binance's error."""
        account = self._book.account
        before = account.locked_by_asset()
        for order_id in ids:
            if len(ids) == 1 or account.order(order_id).status in _OPEN:
                await self._book.live.cancel(order_id)
        canceled = [o for o in (account.order(i) for i in ids) if o.status is OrderStatus.CANCELED]
        after = account.locked_by_asset()
        released = {
            asset: amount - after.get(asset, _ZERO)
            for asset, amount in before.items()
            if amount - after.get(asset, _ZERO) > _ZERO
        }
        return Cancelled(canceled, released)


def _match(order: Order, symbol: str | None) -> bool:
    return symbol is None or order.symbol == symbol


def _no_spot_gtd(tif: TimeInForce | None) -> None:
    """Binance spot has no GTD: it is refused before any order is built (F26 A2)."""
    if tif is TimeInForce.GTD:
        raise shape_error("timeInForce", "spot has no GTD; use GTC, IOC or FOK")
