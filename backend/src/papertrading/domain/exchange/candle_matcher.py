from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from typing import TYPE_CHECKING

from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.rules import round_qty
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import (
    LIMIT_TYPES,
    STOP_TYPES,
    Candle,
    Fill,
    Order,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

if TYPE_CHECKING:
    from papertrading.domain.engine.settings import BacktestSettings

_ZERO = Decimal("0")
_BPS = Decimal("10000")
_HUNDRED = Decimal("100")
_EIGHT_DP = Decimal("0.00000001")
_OPEN = frozenset({OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED})
_MARKET_STOPS = frozenset({OrderType.STOP_LOSS, OrderType.TAKE_PROFIT})
_MARKET_LIKE = frozenset({OrderType.MARKET, OrderType.STOP_LOSS, OrderType.TAKE_PROFIT})
_STOP_LIMITS = frozenset({OrderType.STOP_LOSS_LIMIT, OrderType.TAKE_PROFIT_LIMIT})
_STOP_LOSS_TYPES = frozenset({OrderType.STOP_LOSS, OrderType.STOP_LOSS_LIMIT})


def _d(value: float) -> Decimal:
    return Decimal(str(value))


@dataclass(frozen=True, slots=True)
class _Bar:
    t: int
    o: Decimal
    h: Decimal
    l: Decimal  # noqa: E741 - OHLCV name from the spec
    c: Decimal
    v: Decimal


@dataclass(frozen=True, slots=True)
class _Trail:
    active: bool
    extreme: Decimal
    ref: Decimal


def _bar(candle: Candle) -> _Bar:
    return _Bar(candle.t, _d(candle.o), _d(candle.h), _d(candle.l), _d(candle.c), _d(candle.v))


def _is_open(order: Order) -> bool:
    return order.status in _OPEN


def _once(order: Order) -> bool:
    return order.time_in_force is TimeInForce.IOC or order.time_in_force is TimeInForce.FOK


def _rests_expire(order: Order) -> bool:
    return order.type in _MARKET_LIKE or _once(order)


def _is_falling(order: Order) -> bool:
    return (order.type in _STOP_LOSS_TYPES) == (order.side is Side.SELL)


def _stop_trigger(order: Order, bar: _Bar) -> Decimal | None:
    stop = order.stop_price
    if stop is None:
        return None
    if _is_falling(order):
        if bar.l > stop:
            return None
        return bar.o if bar.o <= stop else stop
    if bar.h < stop:
        return None
    return bar.o if bar.o >= stop else stop


def _activate(order: Order, bar: _Bar, state: _Trail) -> _Trail:
    stop = order.stop_price
    if stop is None:
        return state
    reached = bar.h >= stop if stop > state.ref else bar.l <= stop
    if not reached:
        return state
    favourable = bar.h if order.side is Side.SELL else bar.l
    return _Trail(True, favourable, state.ref)


def _trailing_trigger(order: Order, bar: _Bar, state: _Trail) -> tuple[Decimal | None, _Trail]:
    if not state.active:
        return None, _activate(order, bar, state)
    delta = Decimal(order.trailing_delta or 0) / _BPS
    if order.side is Side.SELL:
        level = state.extreme * (1 - delta)
        if bar.l <= level:
            return (bar.o if bar.o <= level else level), state
        return None, _Trail(True, max(state.extreme, bar.h), state.ref)
    level = state.extreme * (1 + delta)
    if bar.h >= level:
        return (bar.o if bar.o >= level else level), state
    return None, _Trail(True, min(state.extreme, bar.l), state.ref)


def _resting_fires(order: Order, bar: _Bar) -> bool:
    price = order.price
    if price is None:
        return False
    if order.side is Side.BUY:
        return bar.l < price
    return bar.h > price


def _round_qty(value: Decimal) -> Decimal:
    return value.quantize(_EIGHT_DP, rounding=ROUND_DOWN)


class CandleMatcher:
    def __init__(
        self,
        account: Account,
        settings: BacktestSettings,
        symbols: Mapping[str, SymbolInfo] | None = None,
    ) -> None:
        self._account = account
        self._settings = settings
        self._symbols: Mapping[str, SymbolInfo] = symbols or {}
        self._trail: dict[int, _Trail] = {}
        self._triggered: set[int] = set()
        self._used: dict[int, Decimal] = {}
        self._errors: list[ErrorInfo] = []
        self._last_close: Decimal | None = None
        self.ambiguous_candles = 0

    def drain_errors(self) -> list[ErrorInfo]:
        errors, self._errors = self._errors, []
        return errors

    def on_candle(self, candle: Candle) -> list[Fill]:
        bar = _bar(candle)
        self._used = {}
        orders = self._account.open_orders(self._settings.symbol)
        self._adopt(orders, bar)
        fills = self._at_open(orders, bar)
        fills += self._triggers_and_resting(orders, bar)
        for order in orders:
            if _is_open(order) and _once(order):
                self._expire(order, bar.t)
        self._last_close = bar.c
        return fills

    def _adopt(self, orders: Iterable[Order], bar: _Bar) -> None:
        ref = self._last_close if self._last_close is not None else bar.o
        for order in orders:
            if order.trailing_delta is not None and order.order_id not in self._trail:
                self._trail[order.order_id] = _Trail(order.stop_price is None, ref, ref)

    def _at_open(self, orders: Iterable[Order], bar: _Bar) -> list[Fill]:
        fills: list[Fill] = []
        for order in orders:
            if not _is_open(order):
                continue
            if order.type is OrderType.MARKET:
                price = self._slip(bar.o, order.side)
                fills += self._fill(order, price, False, bar)
            elif order.type is OrderType.LIMIT or (
                order.type in _STOP_LIMITS and order.order_id in self._triggered
            ):
                fills += self._taker_limit(order, bar.o, bar)
        return fills

    def _triggers_and_resting(self, orders: Iterable[Order], bar: _Bar) -> list[Fill]:
        suppressed = self._oco_ambiguity(orders, bar)
        fills: list[Fill] = []
        for order in orders:
            if not _is_open(order) or order.order_id in suppressed:
                continue
            if order.type in STOP_TYPES and order.order_id not in self._triggered:
                fills += self._trigger(order, bar)
                continue
            if _is_open(order) and self._is_resting(order):
                fills += self._rest(order, bar)
        return fills

    def _oco_ambiguity(self, orders: Iterable[Order], bar: _Bar) -> set[int]:
        open_orders = [o for o in orders if _is_open(o)]
        suppressed: set[int] = set()
        for order in open_orders:
            if order.type is not OrderType.LIMIT_MAKER or order.order_list_id == -1:
                continue
            sibling = next(
                (
                    o
                    for o in open_orders
                    if o.order_list_id == order.order_list_id and o.order_id != order.order_id
                ),
                None,
            )
            if sibling is None:
                continue
            if _resting_fires(order, bar) and self._stop_fires(sibling, bar):
                suppressed.add(order.order_id)
        if suppressed:
            self.ambiguous_candles += 1
        return suppressed

    def _stop_fires(self, order: Order, bar: _Bar) -> bool:
        if order.type not in STOP_TYPES or order.order_id in self._triggered:
            return False
        return self._peek(order, bar) is not None

    def _peek(self, order: Order, bar: _Bar) -> Decimal | None:
        if order.trailing_delta is not None:
            price, _ = _trailing_trigger(order, bar, self._trail[order.order_id])
            return price
        return _stop_trigger(order, bar)

    def _is_resting(self, order: Order) -> bool:
        if order.type not in LIMIT_TYPES:
            return False
        return order.type not in STOP_TYPES or order.order_id in self._triggered

    def _trigger(self, order: Order, bar: _Bar) -> list[Fill]:
        if order.trailing_delta is not None:
            price, state = _trailing_trigger(order, bar, self._trail[order.order_id])
            self._trail[order.order_id] = state
        else:
            price = _stop_trigger(order, bar)
        if price is None:
            return []
        if _once(order) and price != bar.o:
            return []
        self._triggered.add(order.order_id)
        self._account.mark_triggered(order.order_id, bar.t)
        if order.type in _MARKET_STOPS:
            return self._fill(order, self._slip(price, order.side), False, bar)
        return self._taker_limit(order, price, bar)

    def _taker_limit(self, order: Order, reference: Decimal, bar: _Bar) -> list[Fill]:
        limit = order.price
        if limit is None:
            return []
        if order.side is Side.BUY:
            if reference > limit:
                return []
            fill_price = min(self._slip(reference, Side.BUY), limit)
        else:
            if reference < limit:
                return []
            fill_price = max(self._slip(reference, Side.SELL), limit)
        return self._fill(order, fill_price, False, bar)

    def _rest(self, order: Order, bar: _Bar) -> list[Fill]:
        price = order.price
        if _once(order) or price is None or not _resting_fires(order, bar):
            return []
        return self._fill(order, price, True, bar)

    def _fill(self, order: Order, price: Decimal, is_maker: bool, bar: _Bar) -> list[Fill]:
        remaining = self._remaining(order, price)
        qty = remaining
        cap = self._cap_left(order, bar)
        if cap is not None:
            qty = min(remaining, cap)
        if order.time_in_force is TimeInForce.FOK and qty < remaining:
            self._expire(order, bar.t)
            return []
        if qty <= _ZERO:
            if _rests_expire(order):
                self._expire(order, bar.t)
            return []
        try:
            fill = self._account.apply_fill(order.order_id, price, qty, is_maker, bar.t)
        except DomainError as exc:
            self._errors.append(exc.info)
            self._expire(order, bar.t)
            return []
        self._used[order.order_id] = self._used.get(order.order_id, _ZERO) + qty
        if _rests_expire(order):
            self._expire(order, bar.t)
        return [fill]

    def _remaining(self, order: Order, price: Decimal) -> Decimal:
        quote = order.orig_quote_order_qty
        if quote is None or order.side is Side.SELL:
            return order.orig_qty - order.executed_qty
        return self._quote_qty(order, (quote - order.cummulative_quote_qty) / price)

    def _quote_qty(self, order: Order, raw: Decimal) -> Decimal:
        info = self._symbols.get(order.symbol)
        if info is None:
            return _round_qty(raw)
        market = info.market_lot_size
        lot = market if market is not None and market.step_size > _ZERO else info.lot_size
        return round_qty(raw, lot)

    def _cap_left(self, order: Order, bar: _Bar) -> Decimal | None:
        pct = self._settings.max_volume_pct
        if pct is None:
            return None
        return bar.v * pct / _HUNDRED - self._used.get(order.order_id, _ZERO)

    def _slip(self, price: Decimal, side: Side) -> Decimal:
        factor = self._settings.slippage_bps / _BPS
        if side is Side.BUY:
            return price * (1 + factor)
        return price * (1 - factor)

    def _expire(self, order: Order, now: int) -> None:
        if _is_open(order):
            self._account.expire(order.order_id, now)
