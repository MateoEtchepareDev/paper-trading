"""Algo orders (F26 B1): TWAP and VP on spot and futures. Pure rules and state, no clock.

A driver (the live service or the backtest engine) calls `next_child` at each tick with the market
it can see, places the child IOC order it gets back, and reports the children's state with
`observe`. Each minute of a TWAP or VP order is one slot:

- TWAP sends, at slot k of n, the share quantity x k / n (rounded down to the step), less what has
  filled. A slice that did not fill (or was skipped) carries over to the next slot.
- VP sends the share of the last minute's traded volume for its urgency, capped at what is left.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from enum import StrEnum
from typing import Any

from papertrading.domain.errors import (
    DomainError,
    algo_limit_error,
    fmt_decimal,
    not_required_error,
    shape_error,
)
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import (
    Order,
    OrderRequest,
    OrderSource,
    OrderType,
    Side,
    TimeInForce,
)

MINUTE_MS = 60_000
MIN_DURATION_S = 300
MAX_DURATION_S = 86_400
_ZERO = Decimal("0")
_TWO = Decimal("2")


class AlgoKind(StrEnum):
    TWAP = "TWAP"
    VP = "VP"


class AlgoStatus(StrEnum):
    WORKING = "WORKING"
    FINISHED = "FINISHED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


class Urgency(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


VP_SHARE: Mapping[Urgency, Decimal] = {
    Urgency.LOW: Decimal("0.05"),
    Urgency.MEDIUM: Decimal("0.10"),
    Urgency.HIGH: Decimal("0.20"),
}
OPEN_LIMITS: Mapping[tuple[bool, AlgoKind], int] = {
    (True, AlgoKind.TWAP): 30,
    (True, AlgoKind.VP): 10,
    (False, AlgoKind.TWAP): 20,
    (False, AlgoKind.VP): 20,
}
_MAX_TWAP_NOTIONAL: Mapping[str, Decimal] = {
    "BTCUSDT": Decimal("50000000"),
    "ETHUSDT": Decimal("25000000"),
}
_DEFAULT_MAX_TWAP_NOTIONAL = Decimal("5000000")
_FUTURES_TWAP_MIN_NOTIONAL = Decimal("1000")  # above
_FUTURES_VP_MIN_NOTIONAL = Decimal("10000")  # above
_SPOT_VP_MIN_NOTIONAL = Decimal("1000")  # at least


@dataclass(frozen=True, slots=True)
class AlgoRequest:
    symbol: str
    side: Side
    kind: AlgoKind
    quantity: Decimal
    duration_s: int
    futures: bool = False
    urgency: Urgency | None = None  # VP only
    limit_price: Decimal | None = None
    reduce_only: bool = False  # futures only, not in hedge mode
    position_side: str = "BOTH"


@dataclass(frozen=True, slots=True)
class Market:
    """What a driver can see at a tick. Prices are None when there is no book yet."""

    bid: Decimal | None
    ask: Decimal | None
    minute_volume: Decimal
    info: SymbolInfo


def floor_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= _ZERO:
        return value
    return (value / step).to_integral_value(ROUND_FLOOR) * step


def max_twap_notional(symbol: str) -> Decimal:
    return _MAX_TWAP_NOTIONAL.get(symbol, _DEFAULT_MAX_TWAP_NOTIONAL)


def slot_count(duration_s: int) -> int:
    return (duration_s + 59) // 60


def check_request(req: AlgoRequest, info: SymbolInfo, reference: Decimal, open_count: int) -> None:
    """Refuse a request that breaks Binance's rules for TWAP and VP (the spec's limits). The
    reference is the limit price, or the mid of the book, used for the notional."""
    _check_shape(req)
    _check_duration(req.duration_s)
    _check_lot(req, info)
    _check_notional(req, req.quantity * reference)
    if req.kind is AlgoKind.TWAP:
        per_minute = req.quantity * Decimal(60) / Decimal(req.duration_s)
        if per_minute <= info.lot_size.min_qty:
            raise algo_limit_error(
                "quantity",
                "Filter failure: minQty per minute",
                f"quantity x 60 / duration must be above {fmt_decimal(info.lot_size.min_qty)}",
            )
    limit = OPEN_LIMITS[(req.futures, req.kind)]
    if open_count >= limit:
        raise algo_limit_error(
            "symbol",
            "Filter failure: MAX_NUM_ALGO_ORDERS",
            f"{req.kind} allows {limit} open algo orders here; cancel one before placing another",
        )


def _check_shape(req: AlgoRequest) -> None:
    if req.reduce_only and req.position_side != "BOTH":
        raise shape_error("reduceOnly", "reduceOnly is not allowed in hedge mode")
    if req.reduce_only and not req.futures:
        raise not_required_error("reduceOnly", "reduceOnly is a futures parameter")
    if req.kind is AlgoKind.TWAP and req.urgency is not None:
        raise not_required_error("urgency", "urgency is a VP parameter")
    if req.kind is AlgoKind.VP:
        if req.urgency is None:
            raise shape_error("urgency", "VP needs urgency LOW, MEDIUM or HIGH")
        if not req.futures and req.limit_price is not None:
            raise not_required_error("limitPrice", "spot VP has no price")


def _check_duration(duration_s: int) -> None:
    if not MIN_DURATION_S <= duration_s <= MAX_DURATION_S:
        raise algo_limit_error(
            "duration",
            "Filter failure: duration",
            f"duration must be {MIN_DURATION_S} to {MAX_DURATION_S} seconds",
        )


def _check_lot(req: AlgoRequest, info: SymbolInfo) -> None:
    lot = info.lot_size
    if req.quantity < lot.min_qty or (lot.max_qty > _ZERO and req.quantity > lot.max_qty):
        raise algo_limit_error(
            "quantity",
            "Filter failure: LOT_SIZE",
            f"quantity must be between {fmt_decimal(lot.min_qty)} and {fmt_decimal(lot.max_qty)}",
        )
    if lot.step_size > _ZERO and req.quantity % lot.step_size != _ZERO:
        raise algo_limit_error(
            "quantity",
            "Filter failure: LOT_SIZE",
            f"quantity must be a multiple of {fmt_decimal(lot.step_size)}",
        )


def _check_notional(req: AlgoRequest, notional: Decimal) -> None:
    if req.futures and req.kind is AlgoKind.TWAP:
        if notional <= _FUTURES_TWAP_MIN_NOTIONAL:
            raise _notional("futures TWAP needs a notional above 1,000 USDT")
        if notional > max_twap_notional(req.symbol):
            raise _notional("futures TWAP notional is above the symbol's maximum")
    elif req.futures:
        if notional <= _FUTURES_VP_MIN_NOTIONAL:
            raise _notional("futures VP needs a notional above 10,000 USDT")
    elif req.kind is AlgoKind.VP and notional < _SPOT_VP_MIN_NOTIONAL:
        raise _notional("spot VP needs a notional of at least 1,000 USDT")


def _notional(hint: str) -> DomainError:
    return algo_limit_error("quantity", "Filter failure: NOTIONAL", hint)


def _vp_price(req: AlgoRequest, bid: Decimal, ask: Decimal, tick: Decimal) -> Decimal:
    """LOW rests at the touch on its own side, MEDIUM at mid, HIGH at the far touch. A limit
    price caps it: a buy never pays above it, a sell never sells below it."""
    mid = (bid + ask) / _TWO
    buy = req.side is Side.BUY
    level = {
        Urgency.LOW: bid if buy else ask,
        Urgency.MEDIUM: mid,
        Urgency.HIGH: ask if buy else bid,
    }[req.urgency or Urgency.LOW]
    if req.limit_price is not None:
        level = min(level, req.limit_price) if buy else max(level, req.limit_price)
    rounding = ROUND_FLOOR if buy else ROUND_CEILING
    if tick > _ZERO:
        level = (level / tick).to_integral_value(rounding) * tick
    return level


@dataclass(slots=True)
class AlgoState:
    algo_id: int
    owner: str
    request: AlgoRequest
    start_ms: int
    status: AlgoStatus = AlgoStatus.WORKING
    executed: Decimal = _ZERO
    quote: Decimal = _ZERO
    children: list[int] = field(default_factory=list[int])
    next_slot: int = 1
    last_error: str | None = None

    @property
    def slots(self) -> int:
        return slot_count(self.request.duration_s)

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.request.duration_s * 1000

    @property
    def remaining(self) -> Decimal:
        return self.request.quantity - self.executed

    @property
    def average_price(self) -> Decimal | None:
        return self.quote / self.executed if self.executed > _ZERO else None

    def due_slot(self, now: int) -> int | None:
        """The latest slot due at `now` that has not been decided. Slots that passed while the
        driver was down are skipped: the order resumes at the next minute."""
        elapsed = now - self.start_ms
        if elapsed < 0:
            return None
        if self.request.kind is AlgoKind.TWAP:
            latest = min(self.slots, elapsed // MINUTE_MS + 1)
        elif now >= self.end_ms:
            latest = self.slots
        else:
            latest = min(self.slots - 1, elapsed // MINUTE_MS)
        return latest if latest >= self.next_slot else None

    def next_child(self, now: int, market: Market, has_open: bool) -> OrderRequest | None:
        """The child order due now, or None. A slot is decided once no child is open, so a
        child that is still resting blocks the next slot rather than doubling it."""
        if self.status is not AlgoStatus.WORKING or has_open:
            return None
        slot = self.due_slot(now)
        if slot is None:
            return None
        self.next_slot = slot + 1
        qty = self._slice(slot, market)
        if qty is None:
            return None
        if self.request.kind is AlgoKind.VP:
            return self._vp_child(qty, market)
        return self._twap_child(qty)

    def _slice(self, slot: int, market: Market) -> Decimal | None:
        step = market.info.lot_size.step_size
        if self.request.kind is AlgoKind.TWAP:
            target = floor_step(self.request.quantity * slot / self.slots, step)
            qty = min(target - self.executed, self.remaining)
        else:
            qty = floor_step(
                min(self.remaining, VP_SHARE[self._urgency] * market.minute_volume), step
            )
        if qty <= _ZERO or qty < market.info.lot_size.min_qty:
            return None
        return qty

    @property
    def _urgency(self) -> Urgency:
        return self.request.urgency or Urgency.LOW

    def _vp_child(self, qty: Decimal, market: Market) -> OrderRequest | None:
        if market.bid is None or market.ask is None:
            return None
        price = _vp_price(self.request, market.bid, market.ask, market.info.price_filter.tick_size)
        return self._child(qty, OrderType.LIMIT, price)

    def _twap_child(self, qty: Decimal) -> OrderRequest:
        if self.request.limit_price is None:
            return self._child(qty, OrderType.MARKET, None)
        return self._child(qty, OrderType.LIMIT, self.request.limit_price)

    def _child(self, qty: Decimal, kind: OrderType, price: Decimal | None) -> OrderRequest:
        rests = kind is OrderType.LIMIT
        req = self.request
        return OrderRequest(
            symbol=req.symbol,
            side=req.side,
            type=kind,
            quantity=qty,
            price=price,
            time_in_force=TimeInForce.IOC if rests else None,
            source=OrderSource.ALGO,
            source_id=str(self.algo_id),
            reduce_only=req.reduce_only,
            position_side=req.position_side,
        )

    def observe(self, orders: list[Order]) -> None:
        """Take the children's fills. The totals come from the children, so nothing is counted
        twice and a restart keeps what filled."""
        self.executed = sum((o.executed_qty for o in orders), _ZERO)
        self.quote = sum((o.cummulative_quote_qty for o in orders), _ZERO)
        if self.status is AlgoStatus.WORKING and self.executed >= self.request.quantity:
            self.status = AlgoStatus.FINISHED

    def settle(self, now: int, has_open: bool) -> None:
        """At the end time the rest expires, once no child is still open."""
        if self.status is AlgoStatus.WORKING and now >= self.end_ms and not has_open:
            self.status = AlgoStatus.EXPIRED

    def cancel(self) -> bool:
        """Mark the order cancelled. The driver cancels its open children. False if it had ended."""
        if self.status is not AlgoStatus.WORKING:
            return False
        self.status = AlgoStatus.CANCELLED
        return True

    def to_dict(self) -> dict[str, Any]:
        req = self.request
        return {
            "algo_id": self.algo_id,
            "owner": self.owner,
            "symbol": req.symbol,
            "side": str(req.side),
            "kind": str(req.kind),
            "quantity": fmt_decimal(req.quantity),
            "duration_s": req.duration_s,
            "futures": req.futures,
            "urgency": None if req.urgency is None else str(req.urgency),
            "limit_price": None if req.limit_price is None else fmt_decimal(req.limit_price),
            "reduce_only": req.reduce_only,
            "position_side": req.position_side,
            "start_ms": self.start_ms,
            "status": str(self.status),
            "executed": fmt_decimal(self.executed),
            "quote": fmt_decimal(self.quote),
            "children": list(self.children),
            "next_slot": self.next_slot,
            "last_error": self.last_error,
        }


def state_from_dict(data: Mapping[str, Any]) -> AlgoState:
    urgency = data["urgency"]
    limit = data["limit_price"]
    request = AlgoRequest(
        symbol=str(data["symbol"]),
        side=Side(data["side"]),
        kind=AlgoKind(data["kind"]),
        quantity=Decimal(str(data["quantity"])),
        duration_s=int(data["duration_s"]),
        futures=bool(data["futures"]),
        urgency=None if urgency is None else Urgency(urgency),
        limit_price=None if limit is None else Decimal(str(limit)),
        reduce_only=bool(data["reduce_only"]),
        position_side=str(data["position_side"]),
    )
    return AlgoState(
        algo_id=int(data["algo_id"]),
        owner=str(data["owner"]),
        request=request,
        start_ms=int(data["start_ms"]),
        status=AlgoStatus(data["status"]),
        executed=Decimal(str(data["executed"])),
        quote=Decimal(str(data["quote"])),
        children=[int(c) for c in data["children"]],
        next_slot=int(data["next_slot"]),
        last_error=data["last_error"],
    )


def request_from_mapping(body: Mapping[str, Any], symbol: str, futures: bool) -> AlgoRequest:
    """An algo request from a backtest intent or a tool's arguments (keys in snake case)."""
    try:
        kind = AlgoKind(str(body["kind"]).upper())
        side = Side(str(body["side"]).upper())
        urgency = body.get("urgency")
        limit = body.get("limit_price")
        return AlgoRequest(
            symbol=symbol,
            side=side,
            kind=kind,
            quantity=Decimal(str(body["quantity"])),
            duration_s=int(body["duration_s"]),
            futures=futures,
            urgency=None if urgency is None else Urgency(str(urgency).upper()),
            limit_price=None if limit is None else Decimal(str(limit)),
            reduce_only=bool(body.get("reduce_only", False)),
            position_side=str(body.get("position_side", "BOTH")),
        )
    except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
        raise shape_error("algo", f"expected kind, side, quantity and duration_s ({exc})") from None
