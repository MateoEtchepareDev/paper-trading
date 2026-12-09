"""The hard limits of an agent session (agent-mode.md section 6). A pure policy: `check_order`
returns the first refusal for an order, and the loss and hit checks say when a session must
pause or stop. Percentages are in percent units (60 means 60%).

The LLM can only tighten a limit; the person can loosen one (see `tighten` and `loosen`)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import cast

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
    "max_liquidation_distance_pct",
)
_COUNT_FIELDS = ("orders_per_hour", "min_gap_s", "max_open_orders", "limit_hits", "max_leverage")
# Floors: a higher value is the stricter one (the least distance an order may leave).
_FLOOR_FIELDS = frozenset({"max_liquidation_distance_pct"})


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
    max_leverage: int = 10
    # The least distance, in percent of the mark, that an order may leave its liquidation price
    # at. Its name follows the spec; a higher value is stricter.
    max_liquidation_distance_pct: Decimal = Decimal(10)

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
            "max_leverage": str(self.max_leverage),
            "max_liquidation_distance_pct": fmt_decimal(self.max_liquidation_distance_pct),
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
    # F25 futures: the leverage the order leaves (gross at the marks over equity) and the distance
    # to its liquidation price. The spot notional caps do not apply to a futures order.
    futures: bool = False
    leverage: Decimal | None = None
    liquidation_distance_pct: Decimal | None = None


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
    futures = _futures_refusal(limits, intent)
    if futures is not None:
        return futures
    cap_order = facts.budget * limits.max_order_pct / HUNDRED
    if not intent.futures and intent.notional > cap_order:
        return _refuse(
            "max_order_pct",
            fmt_decimal(intent.notional),
            fmt_decimal(cap_order),
            f"order value {fmt_decimal(intent.notional)} is above the maximum order size "
            f"{fmt_decimal(cap_order)}",
            "send a smaller order",
        )
    if not intent.futures and intent.side == "BUY":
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


def _futures_refusal(limits: Limits, intent: OrderIntent) -> Refusal | None:
    """Futures orders: the leverage the order leaves, and the distance from the mark to the
    liquidation price it leaves. A spot order carries neither and is not checked here."""
    if intent.leverage is not None and intent.leverage > limits.max_leverage:
        return _refuse(
            "max_leverage",
            str(intent.leverage),
            str(limits.max_leverage),
            f"leverage {intent.leverage}x is above the maximum {limits.max_leverage}x",
            "use less leverage",
        )
    distance = intent.liquidation_distance_pct
    if distance is not None and distance < limits.max_liquidation_distance_pct:
        return _refuse(
            "max_liquidation_distance_pct",
            fmt_decimal(distance),
            fmt_decimal(limits.max_liquidation_distance_pct),
            f"the liquidation price would be {fmt_decimal(distance)}% from the mark, closer "
            f"than the minimum {fmt_decimal(limits.max_liquidation_distance_pct)}%",
            "use less leverage or a smaller order",
        )
    return None


def liquidation_distance_pct(liquidation_price: Decimal, mark: Decimal) -> Decimal:
    """The distance from the mark to the liquidation price, in percent of the mark."""
    if mark <= 0:
        return Decimal(0)
    return abs(liquidation_price - mark) / mark * HUNDRED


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
        looser = new < old if name == "min_gap_s" or name in _FLOOR_FIELDS else new > old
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


# Supervisor sessions (F33): the limits on child runs, the parameter ranges of the allowed
# strategies, and the checks on a child start and stop. Order-level limits do not apply.

MIN_RUN_HOURS_RANGE = (1, 24)
MAX_STARTS_RANGE = (1, 24)
MAX_CHILDREN_RANGE = (1, 5)
DEFAULT_MIN_RUN_HOURS = 4
DEFAULT_MAX_STARTS = 4
DEFAULT_MAX_CHILDREN = 2
MAX_ALLOWED = 5
HOUR_MS_SUPERVISE = 3_600_000
DAY_MS_SUPERVISE = 86_400_000


@dataclass(frozen=True, slots=True)
class SupervisorLimits:
    min_run_hours: int = DEFAULT_MIN_RUN_HOURS
    max_starts_per_day: int = DEFAULT_MAX_STARTS
    max_children: int = DEFAULT_MAX_CHILDREN

    def describe(self) -> dict[str, str]:
        return {
            "min_run_hours": str(self.min_run_hours),
            "max_starts_per_day": str(self.max_starts_per_day),
            "max_children": str(self.max_children),
        }


def _in_range(name: str, value: int, bounds: tuple[int, int]) -> int:
    low, high = bounds
    if not low <= value <= high:
        raise shape_error(name, f"{name} must be from {low} to {high}")
    return value


def supervisor_limits(
    min_run_hours: int | None = None,
    max_starts_per_day: int | None = None,
    max_children: int | None = None,
) -> SupervisorLimits:
    return SupervisorLimits(
        min_run_hours=_in_range(
            "min_run_hours",
            DEFAULT_MIN_RUN_HOURS if min_run_hours is None else min_run_hours,
            MIN_RUN_HOURS_RANGE,
        ),
        max_starts_per_day=_in_range(
            "max_starts_per_day",
            DEFAULT_MAX_STARTS if max_starts_per_day is None else max_starts_per_day,
            MAX_STARTS_RANGE,
        ),
        max_children=_in_range(
            "max_children",
            DEFAULT_MAX_CHILDREN if max_children is None else max_children,
            MAX_CHILDREN_RANGE,
        ),
    )


@dataclass(frozen=True, slots=True)
class ParamRange:
    """A parameter's allowed values: a number range (low to high) or a list of choices."""

    low: Decimal | None = None
    high: Decimal | None = None
    choices: tuple[str, ...] = ()

    def contains(self, value: object) -> bool:
        if self.choices:
            return str(value) in self.choices
        try:
            number = Decimal(str(value))
        except (ArithmeticError, ValueError):
            return False
        if self.low is not None and number < self.low:
            return False
        return self.high is None or number <= self.high

    def describe(self) -> str:
        if self.choices:
            return "[" + ", ".join(self.choices) + "]"
        return f"{fmt_decimal(self.low or Decimal(0))} to {fmt_decimal(self.high or Decimal(0))}"


@dataclass(frozen=True, slots=True)
class Allowed:
    """One strategy a supervisor may run: a saved version, its parameter ranges and the summary
    of the backtest that qualified it."""

    name: str
    version: int
    ranges: Mapping[str, ParamRange]
    summary: Mapping[str, str]

    def ref(self) -> str:
        return f"{self.name}@{self.version}"


@dataclass(frozen=True, slots=True)
class ChildFacts:
    """What a child start needs to be checked: the session, the request and its funds."""

    session_symbols: tuple[str, ...]
    symbol: str
    base: Decimal | None
    quote: Decimal
    free: Decimal
    running: int
    starts_today: int
    allowed: Allowed | None
    name: str
    version: int
    params: Mapping[str, object]
    min_quote: Decimal = Decimal(
        0
    )  # the symbol's minimum order value: a child below it never trades


def check_child_start(limits: SupervisorLimits, facts: ChildFacts) -> Refusal | None:
    """The first limit a child start breaks, or None. Strategy first, then parameters, symbol,
    funding, the running count and the starts of the day."""
    if facts.allowed is None:
        return _refuse(
            "strategy",
            f"{facts.name}@{facts.version}",
            "the session's allowed strategies",
            f"{facts.name}@{facts.version} is not an allowed strategy of this session",
            "start one of the allowed strategies listed in the session",
        )
    for name, value in facts.params.items():
        rng = facts.allowed.ranges.get(name)
        if rng is None or not rng.contains(value):
            allowed_text = "saved defaults" if rng is None else rng.describe()
            return _refuse(
                "params",
                f"{name}={value}",
                allowed_text,
                f"parameter {name}={value} is outside the allowed range",
                "use a value inside the range listed in the session",
            )
    if facts.symbol not in facts.session_symbols:
        return _refuse(
            "symbols",
            facts.symbol,
            ",".join(facts.session_symbols),
            f"{facts.symbol} is not a symbol of this session",
            "run only the session's symbols",
        )
    if facts.base is not None and facts.base > 0:
        return _refuse(
            "base_funding",
            fmt_decimal(facts.base),
            "0",
            "child runs take quote only from the session's free balance",
            "give quote and no base",
        )
    if facts.quote < facts.min_quote:
        return _refuse(
            "min_quote",
            fmt_decimal(facts.quote),
            fmt_decimal(facts.min_quote),
            f"quote {fmt_decimal(facts.quote)} is below {facts.symbol}'s minimum order value "
            f"{fmt_decimal(facts.min_quote)}, so the child could never trade",
            f"give a quote in the session's currency (USDT), between "
            f"{fmt_decimal(facts.min_quote)} and the free balance {fmt_decimal(facts.free)}",
        )
    if facts.quote > facts.free:
        return _refuse(
            "free_balance",
            fmt_decimal(facts.quote),
            fmt_decimal(facts.free),
            f"quote {fmt_decimal(facts.quote)} is more than the free balance "
            f"{fmt_decimal(facts.free)}",
            "give a smaller quote, or stop a child first",
        )
    if facts.running >= limits.max_children:
        return _refuse(
            "max_children",
            str(facts.running),
            str(limits.max_children),
            f"{facts.running} child runs are running; the limit is {limits.max_children}",
            "stop a child first (once it is past min_run_hours)",
        )
    if facts.starts_today >= limits.max_starts_per_day:
        return _refuse(
            "max_starts_per_day",
            str(facts.starts_today),
            str(limits.max_starts_per_day),
            f"{facts.starts_today} child starts in the last 24 h; the limit is "
            f"{limits.max_starts_per_day}",
            "wait; the count is rolling over 24 hours",
        )
    return None


def check_child_stop(
    limits: SupervisorLimits, started: int, now: int, risk_stop: bool
) -> Refusal | None:
    """The supervisor may stop a child only after min_run_hours. A child's own risk stop and the
    person's stop are not limited here."""
    if risk_stop:
        return None
    age = now - started
    floor = limits.min_run_hours * HOUR_MS_SUPERVISE
    if age >= floor:
        return None
    return _refuse(
        "min_run_hours",
        f"{age / HOUR_MS_SUPERVISE:.2f} h",
        f"{limits.min_run_hours} h",
        f"the child ran {age / HOUR_MS_SUPERVISE:.2f} h; it cannot be stopped before "
        f"{limits.min_run_hours} h",
        "wait until the minimum run time has passed, or let its own risk stops act",
    )


def find_allowed(allowed: Sequence[Allowed], name: str, version: int) -> Allowed | None:
    for entry in allowed:
        if entry.name == name and entry.version == version:
            return entry
    return None


def check_allowed_list(entries: Sequence[object]) -> None:
    if not 1 <= len(entries) <= MAX_ALLOWED:
        raise shape_error(
            "strategies", f"give 1 to {MAX_ALLOWED} allowed strategies, saved versions only"
        )


def parse_range(name: str, raw: object) -> ParamRange:
    """A parameter's range as the person or the LLM wrote it: {"min": a, "max": b} or a list of
    choices. Anything else is refused with the parameter's name."""
    if isinstance(raw, dict):
        bounds = {str(k): v for k, v in cast(dict[object, object], raw).items()}
        if set(bounds) != {"min", "max"}:
            raise shape_error(name, f"{name} range needs exactly min and max")
        try:
            low, high = Decimal(str(bounds["min"])), Decimal(str(bounds["max"]))
        except (ArithmeticError, ValueError):
            raise shape_error(name, f"{name} min and max must be numbers") from None
        if low > high:
            raise shape_error(name, f"{name} min must not be above max")
        return ParamRange(low=low, high=high)
    if isinstance(raw, (list, tuple)):
        items = cast(Sequence[object], raw)
        choices = tuple(str(c) for c in items)
        if not choices:
            raise shape_error(name, f"{name} needs at least one choice")
        return ParamRange(choices=choices)
    raise shape_error(name, f"{name} must be a {{min, max}} range or a list of choices")


def whole_number(name: str, raw: object) -> int:
    """A whole number as a model or a person writes it: 50, 50.0, "50" or "50.0". Anything that
    is not whole (2.5, "abc", null, a list) is refused with a shape error and a hint."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    try:
        number = Decimal(str(raw).strip()) if not isinstance(raw, bool) else None
    except (ArithmeticError, ValueError):
        number = None
    if number is None or not number.is_finite() or number != number.to_integral_value():
        raise shape_error(name, f"{name} must be a whole number, for example 50")
    return int(number)


def strategy_ref(strategy: str, version: int | None) -> tuple[str, int | None]:
    """The name and version of a strategy: "mean", "mean@1", or "mean" with version 1. Both
    forms may be given only when they agree."""
    name, sep, tail = strategy.partition("@")
    name = name.strip()
    if not name:
        raise shape_error("strategy", "strategy needs a name, for example mean or mean@1")
    if not sep:
        return name, version
    try:
        written = whole_number("strategy", tail)
    except DomainError:
        raise shape_error(
            "strategy", "the version after @ must be a whole number, for example mean@1"
        ) from None
    if version is not None and version != written:
        raise shape_error(
            "strategy",
            f"strategy says {name}@{written} but version is {version}; send one of them, "
            "or both with the same number",
        )
    return name, written


def canonical_number(raw: object) -> object:
    """A numeric parameter value as a number: "50.0" and 50.0 become 50, "0.5" becomes 0.5.
    Anything that is not a number is returned unchanged for the range check to refuse."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str, Decimal)):
        return raw
    try:
        number = Decimal(str(raw).strip())
    except (ArithmeticError, ValueError):
        return raw
    if not number.is_finite():
        return raw
    if number == number.to_integral_value():
        return int(number)
    return float(number)


def normalize_params(params: Mapping[str, object], allowed: Allowed) -> dict[str, object]:
    """Numeric parameters with their numbers in the right type, so the strategy reads 50, not
    "50.0". Choice parameters are left as written."""
    out: dict[str, object] = {}
    for key, value in params.items():
        rng = allowed.ranges.get(key)
        out[key] = value if rng is None or rng.choices else canonical_number(value)
    return out
