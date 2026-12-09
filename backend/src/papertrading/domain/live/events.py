"""The event feed (F17): kinds, severities, drafts built from fills and order changes, the
notify rule and the price alert rules. Pure: nothing here reads or writes anything."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal
from papertrading.domain.models import Fill, Order, OrderStatus

PAPER_SOURCE = "paper"
SYSTEM_SOURCE = "system"
LIVE_PREFIX = "L-"
ALERT_PREFIX = "A-"
LIVE_FILL = "live_fill"  # notify-rule name for fills of live runs
ALERT_LIMIT = 50
DEFAULT_COOLDOWN_MIN = 60
MAX_COOLDOWN_MIN = 7 * 24 * 60
MAX_CHANGE_PCT = Decimal("1000")


class EventKind(StrEnum):
    ORDER_FILLED = "order_filled"
    ORDER_PARTIALLY_FILLED = "order_partially_filled"
    ORDER_CANCELED = "order_canceled"
    ORDER_EXPIRED = "order_expired"
    ORDER_REJECTED = "order_rejected"
    RISK_STOP = "risk_stop"
    RUN_STARTED = "run_started"
    RUN_STOPPED = "run_stopped"
    RUN_FAILED = "run_failed"
    GAP = "gap"
    MATCHING_PAUSED = "matching_paused"
    STREAM_STALE = "stream_stale"
    STREAM_RECOVERED = "stream_recovered"
    PRICE_ALERT = "price_alert"
    WEBHOOK_FAILED = "webhook_failed"
    AGENT_STARTED = "agent_started"
    AGENT_STOPPED = "agent_stopped"
    AGENT_PAUSED = "agent_paused"
    AGENT_RESUMED = "agent_resumed"
    AGENT_WAKE = "agent_wake"
    AGENT_DRIVER_SILENT = "agent_driver_silent"
    AGENT_LIMITS = "agent_limits"
    AGENT_DECISION = "agent_decision"
    LIQUIDATION = "liquidation"
    FUNDING = "funding"
    MARGIN_CALL = "margin_call"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


SEVERITY_RANK: dict[str, int] = {Severity.INFO: 0, Severity.WARNING: 1, Severity.CRITICAL: 2}

DEFAULT_SEVERITY: dict[EventKind, Severity] = {
    EventKind.ORDER_FILLED: Severity.INFO,
    EventKind.ORDER_PARTIALLY_FILLED: Severity.INFO,
    EventKind.ORDER_CANCELED: Severity.INFO,
    EventKind.ORDER_EXPIRED: Severity.INFO,
    EventKind.ORDER_REJECTED: Severity.INFO,
    EventKind.RISK_STOP: Severity.WARNING,
    EventKind.RUN_STARTED: Severity.INFO,
    EventKind.RUN_STOPPED: Severity.INFO,
    EventKind.RUN_FAILED: Severity.CRITICAL,
    EventKind.GAP: Severity.WARNING,
    EventKind.MATCHING_PAUSED: Severity.WARNING,
    EventKind.STREAM_STALE: Severity.WARNING,
    EventKind.STREAM_RECOVERED: Severity.INFO,
    EventKind.PRICE_ALERT: Severity.INFO,
    EventKind.WEBHOOK_FAILED: Severity.WARNING,
    EventKind.AGENT_STARTED: Severity.INFO,
    EventKind.AGENT_STOPPED: Severity.INFO,
    EventKind.AGENT_PAUSED: Severity.WARNING,
    EventKind.AGENT_RESUMED: Severity.INFO,
    EventKind.AGENT_WAKE: Severity.INFO,
    EventKind.AGENT_DRIVER_SILENT: Severity.WARNING,
    EventKind.AGENT_LIMITS: Severity.INFO,
    EventKind.AGENT_DECISION: Severity.INFO,
    EventKind.LIQUIDATION: Severity.CRITICAL,
    EventKind.FUNDING: Severity.INFO,
    EventKind.MARGIN_CALL: Severity.WARNING,
}

RULE_KINDS: frozenset[str] = frozenset({*(k.value for k in EventKind), LIVE_FILL})
DEFAULT_NOTIFY_KINDS: frozenset[str] = frozenset(
    {
        EventKind.RISK_STOP.value,
        EventKind.RUN_FAILED.value,
        EventKind.GAP.value,
        EventKind.PRICE_ALERT.value,
        EventKind.LIQUIDATION.value,
        EventKind.MARGIN_CALL.value,
        LIVE_FILL,
    }
)
_TERMINAL_KINDS = {
    OrderStatus.CANCELED: EventKind.ORDER_CANCELED,
    OrderStatus.EXPIRED: EventKind.ORDER_EXPIRED,
    OrderStatus.REJECTED: EventKind.ORDER_REJECTED,
}


@dataclass(frozen=True, slots=True)
class FeedDraft:
    """One feed event before it is stored; the store gives it an id."""

    time: int
    kind: str
    severity: str
    source: str
    message: str
    data: Mapping[str, object] = field(default_factory=dict[str, object])


def draft(
    kind: EventKind,
    time: int,
    source: str,
    message: str,
    data: Mapping[str, object] | None = None,
) -> FeedDraft:
    return FeedDraft(
        time=time,
        kind=kind.value,
        severity=DEFAULT_SEVERITY[kind].value,
        source=source,
        message=message,
        data=dict(data or {}),
    )


def is_live_source(source: str) -> bool:
    return source.startswith(LIVE_PREFIX)


def fill_drafts(
    time: int, fills: Sequence[Fill], orders: Mapping[int, Order], source: str
) -> list[FeedDraft]:
    """One event per fill: filled when its order is complete, partially filled otherwise."""
    out: list[FeedDraft] = []
    for fill in fills:
        order = orders.get(fill.order_id)
        complete = order is not None and order.status is OrderStatus.FILLED
        kind = EventKind.ORDER_FILLED if complete else EventKind.ORDER_PARTIALLY_FILLED
        qty, price = fmt_decimal(fill.qty), fmt_decimal(fill.price)
        message = f"{fill.side} {qty} {fill.symbol} at {price} (order {fill.order_id})"
        data: dict[str, object] = {
            "order_id": fill.order_id,
            "trade_id": fill.trade_id,
            "symbol": fill.symbol,
            "side": str(fill.side),
            "qty": str(fill.qty),
            "price": str(fill.price),
        }
        out.append(draft(kind, time, source, message, data))
    return out


def status_drafts(
    time: int, source: str, before: Mapping[int, OrderStatus], orders: Iterable[Order]
) -> list[FeedDraft]:
    """Cancel, expiry and rejection of orders whose status changed since `before`."""
    out: list[FeedDraft] = []
    for order in orders:
        kind = _TERMINAL_KINDS.get(order.status)
        if kind is None or before.get(order.order_id) == order.status:
            continue
        message = f"{order.symbol} {order.side} order {order.order_id} {order.status.lower()}"
        data: dict[str, object] = {"order_id": order.order_id, "symbol": order.symbol}
        out.append(draft(kind, time, source, message, data))
    return out


def parse_kinds(raw: Iterable[str]) -> frozenset[str]:
    """Validate notify or filter kinds; an unknown name gets a hint with the valid ones."""
    names = frozenset(name.strip() for name in raw if name.strip())
    unknown = sorted(names - RULE_KINDS)
    if unknown:
        raise DomainError(
            ErrorInfo(
                code="invalid_request",
                message=f"unknown event kind: {', '.join(unknown)}",
                hint=f"use kinds from: {', '.join(sorted(RULE_KINDS))}",
                location="kinds",
            )
        )
    return names


def parse_severity(raw: str) -> Severity:
    try:
        return Severity(raw.strip().lower())
    except ValueError:
        raise DomainError(
            ErrorInfo(
                code="invalid_request",
                message=f"unknown severity: {raw}",
                hint="use info, warning or critical",
                location="min_severity",
            )
        ) from None


@dataclass(frozen=True, slots=True)
class NotifyRule:
    """Which events are pushed to the webhook: their kinds and the least severity."""

    kinds: frozenset[str]
    min_severity: Severity


DEFAULT_RULE = NotifyRule(DEFAULT_NOTIFY_KINDS, Severity.INFO)


def notifies(rule: NotifyRule, kind: str, severity: str, source: str) -> bool:
    if kind == EventKind.WEBHOOK_FAILED.value:
        return False
    fill_kinds = (EventKind.ORDER_FILLED.value, EventKind.ORDER_PARTIALLY_FILLED.value)
    effective = LIVE_FILL if kind in fill_kinds and is_live_source(source) else kind
    if effective not in rule.kinds:
        return False
    return SEVERITY_RANK.get(severity, 0) >= SEVERITY_RANK[rule.min_severity]


class AlertCondition(StrEnum):
    PRICE_ABOVE = "price_above"
    PRICE_BELOW = "price_below"
    CHANGE_UP_PCT = "change_up_pct"
    CHANGE_DOWN_PCT = "change_down_pct"


class AlertMode(StrEnum):
    ONCE = "once"
    REPEAT = "repeat"


PRICE_CONDITIONS = frozenset({AlertCondition.PRICE_ABOVE, AlertCondition.PRICE_BELOW})


@dataclass(frozen=True, slots=True)
class PriceAlert:
    alert_id: str
    symbol: str
    condition: AlertCondition
    value: Decimal
    mode: AlertMode
    cooldown_ms: int
    created: int
    last_fired: int | None = None


def _invalid(location: str, message: str, hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(code="invalid_request", message=message, hint=hint, location=location)
    )


def check_alert_fields(
    condition: str, value: Decimal, mode: str, cooldown_min: int | None
) -> tuple[AlertCondition, AlertMode, int]:
    """Validate what the person or the LLM sent for an alert; returns the typed fields and the
    cooldown in milliseconds."""
    try:
        cond = AlertCondition(condition)
    except ValueError:
        names = ", ".join(c.value for c in AlertCondition)
        raise _invalid(
            "condition", f"unknown condition: {condition}", f"use one of: {names}"
        ) from None
    if not value.is_finite() or value <= 0:
        raise _invalid("value", "value must be a number above 0", "give a positive value")
    if cond not in PRICE_CONDITIONS and value > MAX_CHANGE_PCT:
        raise _invalid(
            "value",
            f"a percentage alert must be at most {MAX_CHANGE_PCT}",
            "give the 24 h change in percent, e.g. 5 for 5%",
        )
    try:
        alert_mode = AlertMode(mode)
    except ValueError:
        raise _invalid("mode", f"unknown mode: {mode}", "use once or repeat") from None
    minutes = DEFAULT_COOLDOWN_MIN if cooldown_min is None else cooldown_min
    if not (1 <= minutes <= MAX_COOLDOWN_MIN):
        raise _invalid(
            "cooldown_min",
            f"cooldown must be from 1 to {MAX_COOLDOWN_MIN} minutes",
            "a repeat alert waits this long between firings",
        )
    return cond, alert_mode, minutes * 60_000


def price_alert_fires(alert: PriceAlert, price: Decimal) -> bool:
    """A trade strictly beyond the level; touching the level does not fire."""
    if alert.condition is AlertCondition.PRICE_ABOVE:
        return price > alert.value
    if alert.condition is AlertCondition.PRICE_BELOW:
        return price < alert.value
    return False


def change_alert_fires(alert: PriceAlert, change_pct: Decimal) -> bool:
    if alert.condition is AlertCondition.CHANGE_UP_PCT:
        return change_pct >= alert.value
    if alert.condition is AlertCondition.CHANGE_DOWN_PCT:
        return change_pct <= -alert.value
    return False


def cooldown_passed(alert: PriceAlert, now: int) -> bool:
    return alert.last_fired is None or now - alert.last_fired >= alert.cooldown_ms


def alert_message(alert: PriceAlert, observed: Decimal) -> str:
    if alert.condition in PRICE_CONDITIONS:
        word = "above" if alert.condition is AlertCondition.PRICE_ABOVE else "below"
        return f"{alert.symbol} traded {word} {alert.value}: last trade {observed}"
    word = "up" if alert.condition is AlertCondition.CHANGE_UP_PCT else "down"
    return f"{alert.symbol} 24 h change {word} to {observed}% (alert at {alert.value}%)"


def alert_draft(alert: PriceAlert, observed: Decimal, time: int) -> FeedDraft:
    data: dict[str, object] = {
        "alert_id": alert.alert_id,
        "symbol": alert.symbol,
        "condition": alert.condition.value,
        "value": str(alert.value),
        "observed": str(observed),
    }
    return draft(EventKind.PRICE_ALERT, time, alert.alert_id, alert_message(alert, observed), data)


def stream_draft(symbol: str, stale: bool, time: int) -> FeedDraft:
    if stale:
        return draft(
            EventKind.STREAM_STALE,
            time,
            SYSTEM_SOURCE,
            f"{symbol} stream stale: no trades or book updates",
        )
    return draft(EventKind.STREAM_RECOVERED, time, SYSTEM_SOURCE, f"{symbol} stream recovered")
