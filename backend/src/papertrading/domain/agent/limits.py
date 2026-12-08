"""The hard limits of an agent session (agent-mode.md section 6). A pure policy: `check_order`
returns the first refusal for an order, and the loss and hit checks say when a session must
pause or stop. Percentages are in percent units (60 means 60%).

The LLM can only tighten a limit; the person can loosen one (see `tighten` and `loosen`)."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal

from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal, shape_error

HUNDRED = Decimal(100)
ALL_TYPES = frozenset(
    {
        "MARKET",
        "LIMIT",
        "LIMIT_MAKER",
        "STOP_LOSS",
        "STOP_LOSS_LIMIT",
        "TAKE_PROFIT",
        "TAKE_PROFIT_LIMIT",
        "TRAILING",
    }
)
HOUR_MS = 3_600_000
REFUSAL = "agent_limit"
# Numeric limits: the tighter direction is down for the caps and up for the time gap.
_PERCENT_FIELDS = (
    "max_position_pct",
    "max_order_pct",
    "price_band_pct",
    "daily_loss_pct",
    "total_loss_pct",
)
_COUNT_FIELDS = ("orders_per_hour", "min_gap_s", "max_open_orders", "limit_hits")


@dataclass(frozen=True, slots=True)
class Limits:
    order_types: frozenset[str] = ALL_TYPES
    max_position_pct: Decimal = Decimal(60)
    max_order_pct: Decimal = Decimal(30)
    orders_per_hour: int = 6
    min_gap_s: int = 60
    max_open_orders: int = 5
    price_band_pct: Decimal = Decimal(5)
    daily_loss_pct: Decimal = Decimal(5)
    total_loss_pct: Decimal = Decimal(20)
    limit_hits: int = 5

    def describe(self) -> dict[str, str]:
        return {
            "order_types": ",".join(sorted(self.order_types)),
            "max_position_pct": fmt_decimal(self.max_position_pct),
            "max_order_pct": fmt_decimal(self.max_order_pct),
            "orders_per_hour": str(self.orders_per_hour),
            "min_gap_s": str(self.min_gap_s),
            "max_open_orders": str(self.max_open_orders),
            "price_band_pct": fmt_decimal(self.price_band_pct),
            "daily_loss_pct": fmt_decimal(self.daily_loss_pct),
            "total_loss_pct": fmt_decimal(self.total_loss_pct),
            "limit_hits": str(self.limit_hits),
        }


DEFAULT_LIMITS = Limits()


@dataclass(frozen=True, slots=True)
class OrderIntent:
    symbol: str
    side: str
    order_type: str
    notional: Decimal
    price: Decimal | None
    trailing: bool = False
    prices: tuple[Decimal, ...] = ()


@dataclass(frozen=True, slots=True)
class Facts:
    """What the policy needs about the session and the market when an order arrives."""

    now: int
    symbols: tuple[str, ...]
    budget: Decimal
    position_value: Decimal
    orders_last_hour: int
    last_order_time: int | None
    open_orders: int
    last_price: Decimal | None
    fresh: bool


@dataclass(frozen=True, slots=True)
class Refusal:
    limit: str
    current: str
    allowed: str
    hint: str
    message: str
    code: str = REFUSAL
    details: dict[str, str] = field(default_factory=dict[str, str])

    def error(self) -> DomainError:
        return DomainError(
            ErrorInfo(
                code=self.code,
                message=f"limit {self.limit}: {self.message}",
                hint=self.hint,
                location=self.limit,
                details={"limit": self.limit, "current": self.current, "allowed": self.allowed},
            )
        )


def _refuse(limit: str, current: str, allowed: str, message: str, hint: str) -> Refusal:
    return Refusal(limit=limit, current=current, allowed=allowed, message=message, hint=hint)


def check_order(limits: Limits, intent: OrderIntent, facts: Facts) -> Refusal | None:
    """The first limit the order breaks, or None when it may go through."""
    if intent.symbol not in facts.symbols:
        return _refuse(
            "symbols",
            intent.symbol,
            ",".join(facts.symbols),
            f"{intent.symbol} is not a symbol of this session",
            "trade only the symbols the session was started with",
        )
    order_type = "TRAILING" if intent.trailing else intent.order_type
    if order_type not in limits.order_types:
        return _refuse(
            "order_types",
            order_type,
            ",".join(sorted(limits.order_types)),
            f"order type {order_type} is not allowed for this session",
            "use one of the allowed order types",
        )
    if not facts.fresh or facts.last_price is None:
        return _refuse(
            "fresh_data",
            "stale",
            "live",
            "the market stream is stale or has no price yet",
            "wait for the next wake-up; orders resume when the stream is live",
        )
    prices = intent.prices or tuple(p for p in (intent.price,) if p is not None)
    band = _band_refusal(limits, prices, facts.last_price)
    if band is not None:
        return band
    cap_order = facts.budget * limits.max_order_pct / HUNDRED
    if intent.notional > cap_order:
        return _refuse(
            "max_order_pct",
            fmt_decimal(intent.notional),
            fmt_decimal(cap_order),
            f"order value {fmt_decimal(intent.notional)} is above the maximum order size "
            f"{fmt_decimal(cap_order)}",
            "send a smaller order",
        )
    if intent.side == "BUY":
        cap_position = facts.budget * limits.max_position_pct / HUNDRED
        after = facts.position_value + intent.notional
        if after > cap_position:
            return _refuse(
                "max_position_pct",
                fmt_decimal(after),
                fmt_decimal(cap_position),
                f"the position would be worth {fmt_decimal(after)}, above the maximum "
                f"{fmt_decimal(cap_position)}",
                "buy less, or sell part of the position first",
            )
    if facts.orders_last_hour >= limits.orders_per_hour:
        return _refuse(
            "orders_per_hour",
            str(facts.orders_last_hour),
            str(limits.orders_per_hour),
            f"{facts.orders_last_hour} orders in the last hour; the limit is "
            f"{limits.orders_per_hour}",
            "wait for the next wake-up; cancels do not count",
        )
    if facts.last_order_time is not None and facts.now - facts.last_order_time < (
        limits.min_gap_s * 1000
    ):
        gap = (facts.now - facts.last_order_time) // 1000
        return _refuse(
            "min_gap_s",
            str(gap),
            str(limits.min_gap_s),
            f"the last order was {gap} s ago; orders need {limits.min_gap_s} s between them",
            "wait and try again",
        )
    if facts.open_orders >= limits.max_open_orders:
        return _refuse(
            "max_open_orders",
            str(facts.open_orders),
            str(limits.max_open_orders),
            f"{facts.open_orders} orders are open; the limit is {limits.max_open_orders}",
            "cancel an open order first",
        )
    return None


def _band_refusal(
    limits: Limits, prices: tuple[Decimal, ...], last: Decimal | None
) -> Refusal | None:
    """Every price the order carries (limit, stop) must sit within the band around the last
    price. With no last price the freshness check refuses the order instead."""
    if last is None or last <= 0:
        return None
    low = last * (1 - limits.price_band_pct / HUNDRED)
    high = last * (1 + limits.price_band_pct / HUNDRED)
    for price in prices:
        deviation = abs(price - last) / last * HUNDRED
        if deviation > limits.price_band_pct:
            return _refuse(
                "price_band_pct",
                fmt_decimal(price),
                f"{fmt_decimal(low)} to {fmt_decimal(high)}",
                f"{fmt_decimal(price)} is {deviation:.1f}% from last {fmt_decimal(last)}, "
                f"allowed {fmt_decimal(limits.price_band_pct)}%",
                "check the price; orders must stay within the band around the last price",
            )
    return None


def daily_loss_hit(limits: Limits, day_equity: Decimal, equity: Decimal) -> bool:
    """Equity fell by the daily loss percentage from the equity at the start of the UTC day."""
    return equity <= day_equity * (1 - limits.daily_loss_pct / HUNDRED)


def total_loss_hit(limits: Limits, start_equity: Decimal, equity: Decimal) -> bool:
    return equity <= start_equity * (1 - limits.total_loss_pct / HUNDRED)


def hits_pause(limits: Limits, refusals_last_hour: int) -> bool:
    """True when the refusals in the last hour (this one included) reach the limit."""
    return refusals_last_hour >= limits.limit_hits


def daily_loss_floor(limits: Limits, day_equity: Decimal) -> Decimal:
    return day_equity * (1 - limits.daily_loss_pct / HUNDRED)


def tighten(current: Limits, changes: Mapping[str, object]) -> Limits:
    """Apply changes that only make the session stricter. A looser value is refused."""
    updated = _parse(changes, current)
    for name in _PERCENT_FIELDS + _COUNT_FIELDS:
        new, old = getattr(updated, name), getattr(current, name)
        looser = new < old if name == "min_gap_s" else new > old
        if looser:
            raise _loosen(name, old, new)
    if not updated.order_types <= current.order_types:
        raise _loosen("order_types", ",".join(sorted(current.order_types)), "a wider list")
    return updated


def loosen(current: Limits, changes: Mapping[str, object]) -> Limits:
    """The person's change: any valid value, checked for range only."""
    return _parse(changes, current)


def _loosen(name: str, old: object, new: object) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="limit_loosened",
            message=f"{name} can only be lowered by the agent (was {old}, asked {new}).",
            hint="ask the person to loosen a limit through the app; the agent can only tighten",
            location=name,
        )
    )


def _parse(changes: Mapping[str, object], current: Limits) -> Limits:
    values: dict[str, object] = {}
    for name, raw in changes.items():
        if name == "order_types":
            values[name] = _types(raw)
        elif name in _PERCENT_FIELDS:
            values[name] = _percent(name, raw)
        elif name in _COUNT_FIELDS:
            values[name] = _count(name, raw)
        else:
            raise shape_error(name, f"unknown limit {name}; see get_agent for the limit names")
    return replace(current, **values)  # pyright: ignore[reportArgumentType]


def _percent(name: str, raw: object) -> Decimal:
    try:
        value = Decimal(str(raw))
    except ArithmeticError:
        raise shape_error(name, f"{name} must be a percentage such as 5") from None
    if not (Decimal(0) < value <= HUNDRED):
        raise shape_error(name, f"{name} must be above 0 and at most 100")
    return value


def _count(name: str, raw: object) -> int:
    try:
        value = int(str(raw))
    except ValueError:
        raise shape_error(name, f"{name} must be a whole number") from None
    if value < 1:
        raise shape_error(name, f"{name} must be at least 1")
    return value


def _types(raw: object) -> frozenset[str]:
    if isinstance(raw, str):
        names = [part.strip().upper() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        names = [str(part).strip().upper() for part in raw]  # pyright: ignore[reportUnknownVariableType,reportUnknownArgumentType]
    else:
        raise shape_error("order_types", "order_types must be a list of order type names")
    unknown = [n for n in names if n not in ALL_TYPES]
    if not names or unknown:
        raise shape_error("order_types", f"unknown order types: {', '.join(unknown) or 'none'}")
    return frozenset(names)
