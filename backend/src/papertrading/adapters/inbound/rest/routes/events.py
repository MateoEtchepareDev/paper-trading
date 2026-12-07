"""Events and alerts (F17): the feed, its live stream (SSE), price alerts, the notify rule, and the
webhook URL. The webhook routes need the admin token; the rest is open like the other reads.

The stream polls the feed by id, so a client that reconnects with Last-Event-ID gets every
event after it, once. Host and origin checks wrap the whole app, so the stream is covered.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.schemas import Body
from papertrading.adapters.inbound.rest.security import require_admin
from papertrading.application.alerts import AlertService
from papertrading.application.events import EventFeed
from papertrading.application.ports import FeedEvent
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error
from papertrading.domain.live.events import PriceAlert, parse_kinds, parse_severity

router = APIRouter()
POLL_S = 0.5
KEEPALIVE_S = 15.0
BATCH = 100


class EventOut(BaseModel):
    id: int
    time: int
    kind: str
    severity: str
    source: str
    message: str
    data: dict[str, object]


class EventsOut(BaseModel):
    events: list[EventOut]
    next_since_id: int


class AlertIn(Body):
    symbol: str
    condition: str
    value: str
    mode: str = "once"
    cooldown_min: int | None = None


class AlertOut(BaseModel):
    alert_id: str
    symbol: str
    condition: str
    value: str
    mode: str
    cooldown_min: int
    last_fired: int | None


class RuleIn(Body):
    kinds: list[str] | None = None
    min_severity: str | None = None


class RuleOut(BaseModel):
    kinds: list[str]
    min_severity: str


class AlertsOut(BaseModel):
    alerts: list[AlertOut]
    rule: RuleOut
    webhook_host: str | None


class WebhookIn(Body):
    url: str


class WebhookOut(BaseModel):
    webhook_host: str | None


def _feed(api: ApiContext) -> EventFeed:
    if api.services.feed is None:
        raise DomainError(ErrorInfo(code="events_unavailable", message="The feed is not wired."))
    return api.services.feed


def _alerts(api: ApiContext) -> AlertService:
    if api.services.alerts is None:
        raise DomainError(ErrorInfo(code="events_unavailable", message="Alerts are not wired."))
    return api.services.alerts


def _event_out(event: FeedEvent) -> EventOut:
    return EventOut(
        id=event.id,
        time=event.time,
        kind=event.kind,
        severity=event.severity,
        source=event.source,
        message=event.message,
        data=event.data,
    )


def _alert_out(alert: PriceAlert) -> AlertOut:
    return AlertOut(
        alert_id=alert.alert_id,
        symbol=alert.symbol,
        condition=str(alert.condition),
        value=str(alert.value),
        mode=str(alert.mode),
        cooldown_min=alert.cooldown_ms // 60_000,
        last_fired=alert.last_fired,
    )


def _alerts_out(alerts: AlertService) -> AlertsOut:
    rule = alerts.rule()
    return AlertsOut(
        alerts=[_alert_out(a) for a in alerts.alerts()],
        rule=RuleOut(kinds=sorted(rule.kinds), min_severity=str(rule.min_severity)),
        webhook_host=alerts.webhook_host(),
    )


def _cursor(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise DomainError(
            ErrorInfo(
                code="invalid_request",
                message="Last-Event-ID must be a whole number",
                hint="reconnect with the id of the last event you received",
                location="Last-Event-ID",
            )
        ) from None
    if value < 0:
        raise shape_error("Last-Event-ID", "Last-Event-ID must not be negative")
    return value


def _frame(event: FeedEvent) -> bytes:
    body = json.dumps(_event_out(event).model_dump(), separators=(",", ":"))
    return f"id: {event.id}\nevent: {event.kind}\ndata: {body}\n\n".encode()


def _gap_frame(first: int, last: int) -> bytes:
    text = f"events {first}..{last} were pruned; the oldest kept is {last + 1}"
    return f"event: gap\ndata: {text}\n\n".encode()


def _resume_point(feed: EventFeed, cursor: int) -> tuple[int, bytes | None]:
    """Where a resumed stream starts. If the client's id is older than the oldest kept event,
    the pruned ids are announced once, and the stream continues from the oldest kept."""
    oldest = feed.oldest_id()
    if oldest is None:
        oldest = feed.latest_id() + 1
    if cursor + 1 >= oldest:
        return cursor, None
    return oldest - 1, _gap_frame(cursor + 1, oldest - 1)


async def _stream(feed: EventFeed, cursor: int, request: Request) -> AsyncIterator[bytes]:
    cursor, notice = _resume_point(feed, cursor)
    if notice is not None:
        yield notice
    idle = 0.0
    while not await request.is_disconnected():
        events = feed.after(cursor, BATCH)
        if events:
            for event in events:
                yield _frame(event)
                cursor = event.id
            idle = 0.0
            continue
        await asyncio.sleep(POLL_S)
        idle += POLL_S
        if idle >= KEEPALIVE_S:
            idle = 0.0
            yield b": keep-alive\n\n"


@router.get("/events", response_model=EventsOut, summary="The event feed, by id")
def list_events(
    api: ApiDep,
    since_id: int | None = Query(default=None, ge=0),
    kinds: str | None = None,
    source: str | None = None,
    min_severity: str | None = None,
    limit: int = Query(default=30, ge=1, le=100),
) -> EventsOut:
    chosen = None if kinds is None else parse_kinds(kinds.split(","))
    severity = None if min_severity is None else parse_severity(min_severity)
    page = _feed(api).page(since_id, chosen, source, severity, limit)
    return EventsOut(events=[_event_out(e) for e in page.events], next_since_id=page.next_since_id)


@router.get(
    "/events/stream",
    response_class=StreamingResponse,
    summary="Live events as Server-Sent Events; Last-Event-ID resumes",
)
def stream_events(request: Request, api: ApiDep) -> StreamingResponse:
    feed = _feed(api)
    raw = request.headers.get("last-event-id")
    cursor = feed.latest_id() if raw is None else _cursor(raw)
    return StreamingResponse(
        _stream(feed, cursor, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/alerts", response_model=AlertsOut, summary="Price alerts and the notify rule")
def list_alerts(api: ApiDep) -> AlertsOut:
    return _alerts_out(_alerts(api))


@router.post("/alerts", response_model=AlertOut, summary="Add a price or change alert")
async def add_alert(api: ApiDep, body: AlertIn) -> AlertOut:
    value = _decimal(body.value)
    alert = await _alerts(api).add(
        body.symbol.upper(), body.condition, value, body.mode, body.cooldown_min
    )
    return _alert_out(alert)


@router.delete("/alerts/{alert_id}", response_model=AlertsOut, summary="Remove an alert")
async def remove_alert(alert_id: str, api: ApiDep) -> AlertsOut:
    alerts = _alerts(api)
    await alerts.remove(alert_id)
    return _alerts_out(alerts)


@router.put("/alerts/notify", response_model=AlertsOut, summary="Which events are pushed")
def set_notify(api: ApiDep, body: RuleIn) -> AlertsOut:
    alerts = _alerts(api)
    alerts.set_rule(body.kinds, body.min_severity)
    return _alerts_out(alerts)


@router.put(
    "/settings/webhook",
    response_model=WebhookOut,
    dependencies=[Depends(require_admin)],
    summary="Set the webhook URL (admin); only the host is shown back",
)
def set_webhook(api: ApiDep, body: WebhookIn) -> WebhookOut:
    return WebhookOut(webhook_host=_alerts(api).set_webhook(body.url))


@router.delete(
    "/settings/webhook",
    response_model=WebhookOut,
    dependencies=[Depends(require_admin)],
    summary="Remove the webhook URL (admin)",
)
def clear_webhook(api: ApiDep) -> WebhookOut:
    alerts = _alerts(api)
    alerts.clear_webhook()
    return WebhookOut(webhook_host=None)


def _decimal(raw: str) -> Decimal:
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise shape_error("value", f"value must be a number, got {raw!r}") from None
    if not value.is_finite():
        raise shape_error("value", "value must be a finite number")
    return value
