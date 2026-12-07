"""The event feed and price alerts over MCP (F17): get_events and set_alerts.

The webhook is never set here: it sends data out of the computer, so only the person sets it
(REST, admin token). Results show the webhook's host only.
"""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.tools import (
    ToolFailure,
    _text,
    reports_failures,
    tool_errors,
)
from papertrading.application.alerts import AlertService
from papertrading.application.events import EventFeed
from papertrading.application.ports import FeedEvent
from papertrading.domain.errors import ErrorInfo, shape_error
from papertrading.domain.live.events import (
    PriceAlert,
    Severity,
    parse_kinds,
    parse_severity,
)

_LINE_MAX = 140
_TEXT_MAX = 4_000
DEFAULT_LIMIT = 20
_ACTIONS = ("list", "add", "remove", "notify")


def _clock_text(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%H:%M:%S")


def _clip(text: str) -> str:
    return text if len(text) <= _LINE_MAX else text[: _LINE_MAX - 3] + "..."


def _event_line(event: FeedEvent) -> str:
    return _clip(
        f"#{event.id} {_clock_text(event.time)} {event.severity} {event.kind} "
        f"{event.source}: {event.message}"
    )


def _event_dict(event: FeedEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "time": event.time,
        "kind": event.kind,
        "severity": event.severity,
        "source": event.source,
        "message": event.message,
        "data": event.data,
    }


def _fit(events: list[FeedEvent]) -> list[FeedEvent]:
    """The events that fit in the text: whole lines only, the footer counted in the size."""
    shown: list[FeedEvent] = []
    for event in events:
        lines = [_event_line(e) for e in [*shown, event]]
        footer = f"next since_id={event.id}"
        if len("\n".join([*lines, footer])) > _TEXT_MAX:
            break
        shown.append(event)
    return shown


def _kinds(raw: str | None) -> frozenset[str] | None:
    if raw is None:
        return None
    return parse_kinds(raw.split(","))


def _decimal(name: str, raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise ToolFailure(shape_error(name, f"{name} must be a number, got {raw!r}").info) from None
    if not value.is_finite():
        raise ToolFailure(shape_error(name, f"{name} must be a finite number").info)
    return value


def _severity(raw: str | None) -> Severity | None:
    return None if raw is None else parse_severity(raw)


def _alert_line(alert: PriceAlert) -> str:
    cooldown = (
        "" if alert.mode.value == "once" else f", repeat every {alert.cooldown_ms // 60000} min"
    )
    return f"{alert.alert_id} {alert.symbol} {alert.condition} {alert.value} {alert.mode}{cooldown}"


def _notify_text(alerts: AlertService) -> str:
    rule = alerts.rule()
    kinds = ", ".join(sorted(rule.kinds)) or "none"
    host = alerts.webhook_host()
    webhook = "none" if host is None else f"set ({host})"
    return f"notify {kinds} at {rule.min_severity} or above; webhook: {webhook}"


class EventTools:
    def __init__(self, feed: EventFeed, alerts: AlertService) -> None:
        self._feed = feed
        self._alerts = alerts

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.get_events,
            name="get_events",
            description="The event feed: fills, risk stops, run starts, stops and failures, gaps, "
            "stale streams and price alerts, oldest first. Without since_id: the newest events. "
            "With since_id: the events after it; pass the returned next_since_id to read on. "
            "Filters: kinds (comma-separated), source (paper, a live run id or an alert id), "
            "min_severity (info, warning, critical). limit is 1 to 100.",
        )
        server.add_tool(
            self.set_alerts,
            name="set_alerts",
            description="Price alerts and notifications. action=list shows the alerts and the "
            "notify rule. action=add takes symbol, condition (price_above, price_below, "
            "change_up_pct, change_down_pct: the 24 h change in percent), value, mode (once or "
            "repeat) and cooldown_min for repeat. action=remove takes alert_id. action=notify "
            "sets which events are pushed to the webhook: kinds and min_severity. The webhook "
            "itself is set by the person, not here.",
        )

    @reports_failures
    async def get_events(
        self,
        since_id: int | None = None,
        kinds: str | None = None,
        source: str | None = None,
        min_severity: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> CallToolResult:
        with tool_errors():
            if since_id is not None and since_id < 0:
                raise ToolFailure(
                    ErrorInfo(
                        code="invalid_request",
                        message="since_id must not be negative",
                        hint="use 0 for the oldest kept event, or a since_id from the last result",
                        location="since_id",
                    )
                )
            page = self._feed.page(since_id, _kinds(kinds), source, _severity(min_severity), limit)
        shown = _fit(page.events)
        next_id = shown[-1].id if shown else page.next_since_id
        if not shown:
            text = f"no events; next since_id={next_id}"
        else:
            text = "\n".join([_event_line(e) for e in shown] + [f"next since_id={next_id}"])
        structured = {"events": [_event_dict(e) for e in shown], "next_since_id": next_id}
        return _text(text, structured)

    @reports_failures
    async def set_alerts(
        self,
        action: str,
        symbol: str | None = None,
        condition: str | None = None,
        value: str | None = None,
        mode: str | None = None,
        cooldown_min: int | None = None,
        alert_id: str | None = None,
        kinds: str | None = None,
        min_severity: str | None = None,
    ) -> CallToolResult:
        with tool_errors():
            if action not in _ACTIONS:
                raise ToolFailure(shape_error("action", f"use one of: {', '.join(_ACTIONS)}").info)
            if action == "add":
                alert = await self._add(symbol, condition, value, mode, cooldown_min)
                text = f"alert {_alert_line(alert)} is active"
            elif action == "remove":
                if alert_id is None:
                    raise ToolFailure(shape_error("alert_id", "give the alert_id to remove").info)
                removed = await self._alerts.remove(alert_id)
                text = f"alert {removed.alert_id} removed"
            elif action == "notify":
                chosen = None if kinds is None else kinds.split(",")
                self._alerts.set_rule(chosen, min_severity)
                text = _notify_text(self._alerts)
            else:
                text = self._listing()
        alerts = [
            {
                "alert_id": a.alert_id,
                "symbol": a.symbol,
                "condition": a.condition.value,
                "value": str(a.value),
                "mode": a.mode.value,
            }
            for a in self._alerts.alerts()
        ]
        return _text(text, {"alerts": alerts, "webhook_host": self._alerts.webhook_host()})

    async def _add(
        self,
        symbol: str | None,
        condition: str | None,
        value: str | None,
        mode: str | None,
        cooldown_min: int | None,
    ) -> PriceAlert:
        if symbol is None:
            raise ToolFailure(shape_error("symbol", "give the symbol, e.g. BTCUSDT").info)
        if condition is None:
            raise ToolFailure(shape_error("condition", "give a condition").info)
        number = _decimal("value", value)
        if number is None:
            raise ToolFailure(shape_error("value", "give the level or percent as value").info)
        return await self._alerts.add(
            symbol.upper(), condition, number, mode or "once", cooldown_min
        )

    def _listing(self) -> str:
        alerts = self._alerts.alerts()
        lines = [_alert_line(a) for a in alerts] or ["no alerts; add one with action=add"]
        lines.append(_notify_text(self._alerts))
        return "\n".join(lines)
