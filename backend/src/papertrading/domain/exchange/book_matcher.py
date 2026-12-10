from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Protocol

from papertrading.domain.errors import (
    DomainError,
    fmt_decimal,
    no_market_data_error,
    would_take_error,
)
from papertrading.domain.exchange.book import (
    Level,
    OrderBook,
    PublicTrade,
    opposite_levels,
    through,
    total_qty,
    within,
)
from papertrading.domain.exchange.events import Event, EventType
from papertrading.domain.exchange.rules import round_qty, would_take
from papertrading.domain.exchange.symbols import LotSizeFilter, SymbolInfo
from papertrading.domain.models import (
    LIMIT_TYPES,
    MARKET_STOP_TYPES,
    STOP_LOSS_SIDE_TYPES,
    STOP_TYPES,
    Fill,
    Order,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

_ZERO = Decimal("0")
_MARK = "MARK"
_BPS = Decimal("10000")
_OPEN = frozenset({OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED})
_STOP_LOSS_TYPES = STOP_LOSS_SIDE_TYPES
_MARKET_STOPS = MARKET_STOP_TYPES
_MARKET_LIKE = frozenset({OrderType.MARKET}) | MARKET_STOP_TYPES
TRADE_ID_MEMORY = 10_000


@dataclass(frozen=True, slots=True)
class BookSettings:
    max_book_age_ms: int = 2_000
    stale_ms: int = 10_000
    pending_timeout_ms: int = 10_000
    slippage_bps: Decimal = Decimal("2")


@dataclass(frozen=True, slots=True)
class TrailState:
    active: bool
    extreme: Decimal
    ref: Decimal


@dataclass(frozen=True, slots=True)
class MatcherState:
    """What the matcher must keep across a restart: stops that fired, the trailing peaks, and the
    liquidity each open limit already took at each price level."""

    triggered: frozenset[int]
    trails: dict[int, TrailState]
    crossed: dict[int, dict[Decimal, Decimal]]


class MatchingAccount(Protocol):
    """What the matcher needs from an account: the spot `Account` or one owner's futures account
    (F25), which routes every change through its journal."""

    def place(self, req: OrderRequest, ref_price: Decimal, now: int) -> Order: ...

    def place_oco(
        self, above: OrderRequest, below: OrderRequest, ref_price: Decimal, now: int
    ) -> tuple[Order, Order]: ...

    def place_list(
        self, working: OrderRequest, pending: Sequence[OrderRequest], ref_price: Decimal, now: int
    ) -> tuple[Order, ...]: ...

    def take_activated(self) -> list[Order]: ...

    def set_bnb_price(self, price: Decimal | None) -> None: ...

    def cancel(self, order_id: int, now: int) -> Order: ...

    def order(self, order_id: int) -> Order: ...

    def open_orders(self, symbol: str | None = None) -> list[Order]: ...

    def apply_fill(
        self, order_id: int, price: Decimal, qty: Decimal, is_maker: bool, now: int
    ) -> Fill: ...

    def expire(self, order_id: int, now: int) -> Order: ...

    def mark_triggered(self, order_id: int, now: int) -> None: ...

    def drain_events(self) -> list[Event]: ...


def _is_open(order: Order) -> bool:
    return order.status in _OPEN


def _new_trail(order: Order, price: Decimal) -> TrailState:
    return TrailState(order.stop_price is None, price, price)


class BookMatcher:
    def __init__(
        self,
        account: MatchingAccount,
        settings: BookSettings,
        symbols: Mapping[str, SymbolInfo],
    ) -> None:
        self._account = account
        self._settings = settings
        self._symbols = symbols
        self._books: dict[str, OrderBook] = {}
        self._last: dict[str, Decimal] = {}
        self._marks: dict[str, Decimal] = {}
        self._trail: dict[int, TrailState] = {}
        self._triggered: set[int] = set()
        self._pending: dict[int, int] = {}
        self._crossed: dict[int, dict[Decimal, Decimal]] = {}
        self._seen_ids: dict[str, set[str]] = {}
        self._seen_order: dict[str, deque[str]] = {}
        self._notes: list[Event] = []

    def book(self, symbol: str) -> OrderBook | None:
        return self._books.get(symbol)

    def triggered_ids(self) -> frozenset[int]:
        return frozenset(self._triggered)

    def snapshot(self) -> MatcherState:
        """The restart state of the orders still open; closed orders need none of it."""
        open_ids = {o.order_id for o in self._account.open_orders()}
        return MatcherState(
            triggered=frozenset(self._triggered),
            trails={i: t for i, t in self._trail.items() if i in open_ids},
            crossed={i: dict(c) for i, c in self._crossed.items() if i in open_ids},
        )

    def restore(self, state: MatcherState, now: int) -> None:
        """Reset the transient state after a load or a rollback. Trailing peaks and crossing
        budgets come back from `state`; books, last prices and trade-id memory start empty."""
        self._triggered = set(state.triggered)
        self._trail = dict(state.trails)
        self._crossed = {i: dict(c) for i, c in state.crossed.items()}
        self._notes = []
        self._pending = {}
        self._seen_ids = {}
        self._seen_order = {}
        self._expire_due(now)
        for order in self._account.open_orders():
            if order.executed_qty > _ZERO:
                continue
            if order.type is OrderType.MARKET or (
                order.order_id in self._triggered and order.type in _MARKET_STOPS
            ):
                self._pending[order.order_id] = now

    def last_price(self, symbol: str) -> Decimal | None:
        return self._last.get(symbol)

    def mark_price(self, symbol: str) -> Decimal | None:
        return self._marks.get(symbol)

    def place(self, req: OrderRequest, now: int) -> Order:
        ref = self._reference_price(req)
        if req.type is OrderType.LIMIT_MAKER and req.price is not None:
            self._check_would_take(req, now)
        order = self._account.place(req, ref, now)
        seen = self._stop_price_of(order)
        if order.trailing_delta is not None and seen is not None:
            self._trail[order.order_id] = _new_trail(order, seen)
        if req.type is OrderType.MARKET:
            self._start_market(order, now)
        elif req.type is OrderType.LIMIT:
            self._taker_limit(order, now)
        return order

    def place_oco(self, above: OrderRequest, below: OrderRequest, now: int) -> tuple[Order, Order]:
        if above.type is OrderType.LIMIT_MAKER and above.price is not None:
            self._check_would_take(above, now)
        ref = self._reference_price(above)
        return self._account.place_oco(above, below, ref, now)

    def place_list(
        self, working: OrderRequest, pending: Sequence[OrderRequest], now: int
    ) -> tuple[Order, ...]:
        """An OTO or OTOCO (F26 A1). A LIMIT working order may fill at once; its pending legs
        are then started like any new order."""
        if working.type is OrderType.LIMIT_MAKER and working.price is not None:
            self._check_would_take(working, now)
        ref = self._reference_price(working)
        legs = self._account.place_list(working, pending, ref, now)
        if working.type is OrderType.LIMIT:
            self._taker_limit(legs[0], now)
        self._start_activated(now)
        return legs

    def cancel(self, order_id: int, now: int) -> Order:
        self._pending.pop(order_id, None)
        self._crossed.pop(order_id, None)
        return self._account.cancel(order_id, now)

    def _expire_due(self, now: int) -> list[Order]:
        """Expire every open order whose goodTillDate has passed at `now` (F26 A2). It runs before
        any market event is applied, so a GTD order cannot fill after its expiry."""
        expired: list[Order] = []
        for order in list(self._account.open_orders()):
            if order.good_till_date is not None and order.good_till_date <= now:
                self._account.expire(order.order_id, now)
                expired.append(order)
        return expired

    def on_book(self, book: OrderBook) -> list[Fill]:
        self._expire_due(book.time)
        self._books[book.symbol] = book
        fills: list[Fill] = []
        for order_id in list(self._pending):
            order = self._account.order(order_id)
            if not _is_open(order):
                del self._pending[order_id]
                continue
            if order.symbol != book.symbol or not opposite_levels(book, order.side):
                continue
            del self._pending[order_id]
            fills += self._market_walk(order, book, book.time)
        for order in self._account.open_orders(book.symbol):
            if not _is_open(order) or order.time >= book.time or not self._is_resting(order):
                continue
            fills += self._book_cross(order, book)
        return fills

    def on_trade(self, trade: PublicTrade) -> list[Fill]:
        """Apply one public trade. A trade whose id was already seen for the symbol is ignored.

        Trades without an id are never deduplicated; the caller must not replay them.
        """
        self._expire_due(trade.time)
        if self._is_duplicate(trade):
            return []
        self._last[trade.symbol] = trade.price
        fills: list[Fill] = []
        for order in self._account.open_orders(trade.symbol):
            if not _is_open(order) or order.time >= trade.time:
                continue
            if order.type in STOP_TYPES and order.order_id not in self._triggered:
                if order.trigger_price_type != _MARK:
                    fills += self._on_stop(order, trade.price, trade.time)
            elif self._is_resting(order):
                fills += self._trade_through(order, trade)
        return fills

    def on_mark(self, symbol: str, mark: Decimal, now: int) -> list[Fill]:
        """A mark price update (F25): the stops whose trigger is MARK see it. Stops on LAST
        ignore it, and the trade stream decides them."""
        self._expire_due(now)
        self._marks[symbol] = mark
        fills: list[Fill] = []
        for order in self._account.open_orders(symbol):
            if not _is_open(order) or order.time >= now:
                continue
            if order.type not in STOP_TYPES or order.order_id in self._triggered:
                continue
            if order.trigger_price_type == _MARK:
                fills += self._on_stop(order, mark, now)
        return fills

    def on_tick(self, now: int) -> list[Order]:
        expired = self._expire_due(now)
        timeout = self._settings.pending_timeout_ms
        for order_id, since in list(self._pending.items()):
            if now - since < timeout:
                continue
            del self._pending[order_id]
            order = self._account.order(order_id)
            if not _is_open(order):
                continue
            self._notes.append(
                Event(
                    EventType.NO_MARKET_DATA,
                    now,
                    order_id,
                    {
                        "code": "no_market_data",
                        "hint": (
                            f"no order book update within {timeout} ms; the order expired. "
                            "Check the stream status and place it again"
                        ),
                    },
                )
            )
            self._account.expire(order_id, now)
            expired.append(order)
        return expired

    def drain_events(self) -> list[Event]:
        events = self._account.drain_events() + self._notes
        self._notes = []
        return events

    def _reference_price(self, req: OrderRequest) -> Decimal:
        if req.price is not None:
            return req.price
        book = self._books.get(req.symbol)
        if req.type is OrderType.MARKET and book is not None:
            best = book.best_ask() if req.side is Side.BUY else book.best_bid()
            if best is not None:
                return best
        if req.stop_price is not None:
            return req.stop_price
        last = self._last.get(req.symbol)
        if last is not None:
            return last
        if book is not None:
            best_any = book.best_bid() or book.best_ask()
            if best_any is not None:
                return best_any
        raise no_market_data_error(req.symbol)

    def _check_would_take(self, req: OrderRequest, now: int) -> None:
        book = self._usable(req.symbol, now)
        if book is None or req.price is None:
            return
        bid, ask = book.best_bid(), book.best_ask()
        if bid is None or ask is None or not would_take(req, bid, ask):
            return
        raise would_take_error(req.price, ask if req.side is Side.BUY else bid)

    def _usable(self, symbol: str, now: int) -> OrderBook | None:
        book = self._books.get(symbol)
        if book is None or now - book.time > self._settings.stale_ms:
            return None
        return book

    def _fresh(self, symbol: str, now: int) -> OrderBook | None:
        book = self._books.get(symbol)
        if book is None or now - book.time > self._settings.max_book_age_ms:
            return None
        return book

    def _is_resting(self, order: Order) -> bool:
        if order.type not in LIMIT_TYPES:
            return False
        return order.type not in STOP_TYPES or order.order_id in self._triggered

    def _stop_price_of(self, order: Order) -> Decimal | None:
        if order.trigger_price_type == _MARK:
            return self._marks.get(order.symbol)
        return self._last.get(order.symbol)

    def _on_stop(self, order: Order, price: Decimal, now: int) -> list[Fill]:
        if not self._stop_hit(order, price):
            return []
        self._triggered.add(order.order_id)
        self._account.mark_triggered(order.order_id, now)
        if not _is_open(order):
            return []
        if order.type in _MARKET_STOPS:
            return self._start_market(order, now)
        return self._taker_limit(order, now)

    def _stop_hit(self, order: Order, price: Decimal) -> bool:
        if order.trailing_delta is not None:
            return self._trail_step(order, price)
        stop = order.stop_price
        if stop is None:
            return False
        falling = (order.type in _STOP_LOSS_TYPES) == (order.side is Side.SELL)
        return price <= stop if falling else price >= stop

    def _trail_step(self, order: Order, price: Decimal) -> bool:
        state = self._trail.get(order.order_id) or _new_trail(order, price)
        if not state.active:
            stop = order.stop_price
            if stop is None:
                return False
            reached = price >= stop if stop > state.ref else price <= stop
            self._trail[order.order_id] = TrailState(True, price, state.ref) if reached else state
            return False
        delta = Decimal(order.trailing_delta or 0) / _BPS
        if order.side is Side.SELL:
            level = state.extreme * (1 - delta)
            if price <= level:
                return True
            extreme = max(state.extreme, price)
        else:
            level = state.extreme * (1 + delta)
            if price >= level:
                return True
            extreme = min(state.extreme, price)
        self._trail[order.order_id] = TrailState(True, extreme, state.ref)
        return False

    def _start_market(self, order: Order, now: int) -> list[Fill]:
        book = self._fresh(order.symbol, now)
        if book is None or not opposite_levels(book, order.side):
            self._pending[order.order_id] = now
            return []
        return self._market_walk(order, book, now)

    def _market_walk(self, order: Order, book: OrderBook, now: int) -> list[Fill]:
        levels = opposite_levels(book, order.side)
        fills = self._walk(order, levels, now)
        if not _is_open(order):
            return fills
        price = self._slip(levels[-1][0], order.side, order.symbol)
        qty = self._take_cap(order, price)
        if qty > _ZERO:
            self._notes.append(
                Event(
                    EventType.BOOK_DEPTH_EXCEEDED,
                    now,
                    order.order_id,
                    {
                        "code": "book_depth_exceeded",
                        "qty": fmt_decimal(qty),
                        "price": fmt_decimal(price),
                    },
                )
            )
            fills += self._fill(order, price, qty, False, now)
        self._expire(order, now)
        return fills

    def _taker_limit(self, order: Order, now: int) -> list[Fill]:
        limit = order.price
        if limit is None:
            return []
        book = self._usable(order.symbol, now)
        levels: tuple[Level, ...] = ()
        if book is not None:
            levels = tuple(
                lvl
                for lvl in opposite_levels(book, order.side)
                if within(order.side, lvl[0], limit)
            )
        tif = order.time_in_force
        if tif is TimeInForce.FOK and total_qty(levels) < self._remaining(order):
            self._expire(order, now)
            return []
        fills = self._walk(order, levels, now)
        if tif is TimeInForce.IOC or tif is TimeInForce.FOK:
            self._expire(order, now)
        return fills

    def _walk(self, order: Order, levels: tuple[Level, ...], now: int) -> list[Fill]:
        fills: list[Fill] = []
        step = self._lot_for(order)
        for price, level_qty in levels:
            take = round_qty(min(level_qty, self._take_cap(order, price)), step)
            if take <= _ZERO:
                continue
            got = self._fill(order, price, take, False, now)
            if not got:
                break
            fills += got
            if not _is_open(order):
                break
        return fills

    def _book_cross(self, order: Order, book: OrderBook) -> list[Fill]:
        limit = order.price
        if limit is None:
            return []
        oid = order.order_id
        crossing = [
            (price, qty)
            for price, qty in opposite_levels(book, order.side)
            if through(order.side, price, limit)
        ]
        if not crossing:
            self._crossed.pop(oid, None)
            return []
        taken = self._crossed.get(oid, {})
        budget = self._remaining(order)
        fresh: list[Level] = []
        for price, level_qty in crossing:
            new = max(_ZERO, level_qty - taken.get(price, _ZERO))
            take = round_qty(min(new, budget), self._lot_for(order))
            if take > _ZERO:
                fresh.append((price, take))
                budget -= take
        if not fresh:
            return []
        fills = self._fill(order, limit, total_qty(fresh), True, book.time)
        if not fills:
            return []
        record = self._crossed.setdefault(oid, {})
        for price, take in fresh:
            record[price] = record.get(price, _ZERO) + take
        if not _is_open(order):
            self._crossed.pop(oid, None)
        return fills

    def _trade_through(self, order: Order, trade: PublicTrade) -> list[Fill]:
        limit = order.price
        if limit is None or not through(order.side, trade.price, limit):
            return []
        qty = round_qty(min(self._remaining(order), trade.qty), self._lot_for(order))
        if qty <= _ZERO:
            return []
        return self._fill(order, limit, qty, True, trade.time)

    def _remaining(self, order: Order) -> Decimal:
        return order.orig_qty - order.executed_qty

    def _take_cap(self, order: Order, price: Decimal) -> Decimal:
        quote = order.orig_quote_order_qty
        if quote is None:
            return self._remaining(order)
        left = quote - order.cummulative_quote_qty
        return round_qty(left / price, self._lot_for(order))

    def _lot_for(self, order: Order) -> LotSizeFilter:
        info = self._symbols[order.symbol]
        market = info.market_lot_size
        if order.type in _MARKET_LIKE and market is not None and market.step_size > _ZERO:
            return market
        return info.lot_size

    def _is_duplicate(self, trade: PublicTrade) -> bool:
        if trade.trade_id is None:
            return False
        seen = self._seen_ids.setdefault(trade.symbol, set())
        if trade.trade_id in seen:
            return True
        order = self._seen_order.setdefault(trade.symbol, deque())
        seen.add(trade.trade_id)
        order.append(trade.trade_id)
        if len(order) > TRADE_ID_MEMORY:
            seen.discard(order.popleft())
        return False

    def _slip(self, price: Decimal, side: Side, symbol: str) -> Decimal:
        """Slippage against the trader, rounded to the tick in the same direction."""
        factor = self._settings.slippage_bps / _BPS
        raw = price * (1 + factor) if side is Side.BUY else price * (1 - factor)
        tick = self._symbols[symbol].price_filter.tick_size
        if tick <= _ZERO:
            return raw
        rounding = ROUND_CEILING if side is Side.BUY else ROUND_FLOOR
        return (raw / tick).to_integral_value(rounding=rounding) * tick

    def _fill(
        self, order: Order, price: Decimal, qty: Decimal, is_maker: bool, now: int
    ) -> list[Fill]:
        try:
            fill = self._account.apply_fill(order.order_id, price, qty, is_maker, now)
        except DomainError as exc:
            self._notes.append(
                Event(
                    EventType.FILL_SKIPPED,
                    now,
                    order.order_id,
                    {"code": exc.info.code, "hint": exc.info.hint or exc.info.message},
                )
            )
            self._expire(order, now)
            return []
        return [fill, *self._start_activated(now)]

    def _start_activated(self, now: int) -> list[Fill]:
        """Start the pending legs that a filled working order of a list has just placed."""
        fills: list[Fill] = []
        for order in self._account.take_activated():
            seen = self._stop_price_of(order)
            if order.trailing_delta is not None and seen is not None:
                self._trail[order.order_id] = _new_trail(order, seen)
            if order.type is OrderType.MARKET:
                fills += self._start_market(order, now)
            elif order.type is OrderType.LIMIT:
                fills += self._taker_limit(order, now)
        return fills

    def _expire(self, order: Order, now: int) -> None:
        if _is_open(order):
            self._account.expire(order.order_id, now)
