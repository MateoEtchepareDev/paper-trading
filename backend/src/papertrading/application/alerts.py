"""Price alerts, the notify rule, and the webhook queue (F17).

Trades and ticker checks create alert events; `dispatch` hands the events that the notify rule
selects to the webhook queue. The queue is a background task: it never blocks trading. A send
that fails three times writes a `webhook_failed` event, which is never sent itself.
"""

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from urllib.parse import urlsplit

from papertrading.application.events import EventFeed
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import (
    AlertStore,
    FeedEvent,
    Notifier,
    NotifyError,
    TickerSource,
)
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal, unknown_symbol_error
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.live.events import (
    ALERT_LIMIT,
    DEFAULT_RULE,
    PRICE_CONDITIONS,
    SYSTEM_SOURCE,
    AlertCondition,
    AlertMode,
    EventKind,
    FeedDraft,
    NotifyRule,
    PriceAlert,
    Severity,
    alert_draft,
    change_alert_fires,
    check_alert_fields,
    cooldown_passed,
    draft,
    notifies,
    parse_kinds,
    parse_severity,
    price_alert_fires,
)

logger = logging.getLogger("papertrading.alerts")
CHANGE_REFRESH_MS = 60_000
DISPATCH_BATCH = 500
MAX_BATCH_EVENTS = 50
MAX_BATCH_BYTES = 60 * 1024
TRIES = 3
Clock = Callable[[], int]


def _invalid(location: str, message: str, hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(code="invalid_request", message=message, hint=hint, location=location)
    )


def check_webhook_url(raw: str) -> str:
    """Only http and https URLs with a host. The URL is never echoed in full."""
    url = raw.strip()
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        parts = None
    if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
        raise _invalid(
            "url",
            "the webhook must be an http or https URL",
            "use a full URL, e.g. https://hooks.slack.com/services/...",
        )
    if parts.username is not None or parts.password is not None:
        raise _invalid("url", "the webhook URL must not contain a user name", "remove it")
    return url


def webhook_host(url: str | None) -> str | None:
    return None if url is None else urlsplit(url).hostname


def _as_dict(event: FeedEvent) -> dict[str, object]:
    return {
        "id": event.id,
        "time": event.time,
        "kind": event.kind,
        "severity": event.severity,
        "source": event.source,
        "message": event.message,
        "data": event.data,
    }


def payload_for(batch: Sequence[FeedEvent]) -> dict[str, object]:
    """Slack reads `text`, Discord reads `content`; both carry the same message."""
    if len(batch) == 1:
        only = batch[0]
        return {"text": only.message, "content": only.message, "event": _as_dict(only)}
    text = "\n".join(f"{e.source} {e.kind}: {e.message}" for e in batch)
    return {"text": text, "content": text, "event": {"batch": [_as_dict(e) for e in batch]}}


def _check_not_passed(symbol: str, cond: AlertCondition, value: Decimal, last: Decimal) -> None:
    """An alert that is already true would fire on the next trade for no new reason: refuse it."""
    level = fmt_decimal(value)
    price = fmt_decimal(last)
    if cond is AlertCondition.PRICE_ABOVE and value <= last:
        state = f"already above {level} (last {price})"
        hint = f"{symbol} is {state}; use price_below or a higher level"
    elif cond is AlertCondition.PRICE_BELOW and value >= last:
        state = f"already below {level} (last {price})"
        hint = f"{symbol} is {state}; use price_above or a lower level"
    else:
        return
    raise _invalid("value", f"the level is passed by the last trade: {state}", hint)


class WebhookSender:
    """Posts the notifying feed events, in order, from the persisted dispatch cursor.

    At-least-once: the cursor moves only after a POST succeeds, or after the final failure
    (which writes `webhook_failed` in the same transaction). A crash before the cursor moves
    posts the events again after the restart. One POST at most every `min_gap_s`, with at most
    `max_events` events and `max_bytes` of JSON each; the rest wait for the next POST.
    """

    def __init__(
        self,
        notifier: Notifier,
        feed: EventFeed,
        store: AlertStore,
        clock: Clock,
        *,
        tries: int = TRIES,
        backoff_s: float = 1.0,
        min_gap_s: float = 1.0,
        poll_s: float = 0.2,
        max_events: int = MAX_BATCH_EVENTS,
        max_bytes: int = MAX_BATCH_BYTES,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._notifier = notifier
        self._feed = feed
        self._store = store
        self._clock = clock
        self._tries = tries
        self._backoff_s = backoff_s
        self._min_gap_s = min_gap_s
        self._poll_s = poll_s
        self._max_events = max_events
        self._max_bytes = max_bytes
        self._monotonic = monotonic
        self._task: asyncio.Task[None] | None = None
        self._last_sent: float | None = None

    @property
    def running(self) -> bool:
        return self._task is not None

    def prime(self) -> None:
        """On a fresh database, start the cursor at the newest event: old events are not sent."""
        if self._store.dispatch_cursor() is None:
            self._store.set_dispatch_cursor(self._feed.latest_id())

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def pump(self) -> int:
        """One delivery step. Returns how many events were posted (0 when nothing was sent)."""
        cursor = self._store.dispatch_cursor()
        if cursor is None:
            self.prime()
            return 0
        url = self._store.webhook()
        if url is None:
            latest = self._feed.latest_id()
            if cursor != latest:
                self._store.set_dispatch_cursor(latest)
            return 0
        if self._last_sent is not None and self._monotonic() - self._last_sent < self._min_gap_s:
            return 0
        rule = self._store.rule() or DEFAULT_RULE
        events, position = self._select(cursor, rule)
        if not events:
            if position != cursor:
                self._store.set_dispatch_cursor(position)
            return 0
        error = await self._post(url, events)
        self._last_sent = self._monotonic()
        if error is None:
            self._store.set_dispatch_cursor(position)
            return len(events)
        logger.warning("webhook post failed: %s", error.reason)
        message = (
            f"webhook post failed after {self._tries} tries ({error.reason}); {len(events)} lost"
        )
        with self._store.unit():
            self._feed.record(
                [draft(EventKind.WEBHOOK_FAILED, self._clock(), SYSTEM_SOURCE, message)]
            )
            self._store.set_dispatch_cursor(position)
        return 0

    def _select(self, cursor: int, rule: NotifyRule) -> tuple[list[FeedEvent], int]:
        """The next batch, and the cursor after it: the last event consumed, whether it was sent
        or skipped by the rule."""
        chosen: list[FeedEvent] = []
        position = cursor
        while True:
            page = self._feed.after(position, DISPATCH_BATCH)
            for event in page:
                if notifies(rule, event.kind, event.severity, event.source):
                    if len(chosen) >= self._max_events or (
                        chosen and _size(payload_for([*chosen, event])) > self._max_bytes
                    ):
                        return chosen, position
                    chosen.append(event)
                position = event.id
            if len(page) < DISPATCH_BATCH:
                return chosen, position

    async def _post(self, url: str, events: Sequence[FeedEvent]) -> NotifyError | None:
        payload = payload_for(events)
        last = NotifyError("unknown")
        for attempt in range(1, self._tries + 1):
            try:
                await self._notifier.post(url, payload)
                return None
            except NotifyError as exc:
                last = exc
            except Exception as exc:  # any other failure counts as a failed try
                last = NotifyError(type(exc).__name__)
            if attempt < self._tries:
                await asyncio.sleep(self._backoff_s * attempt)
        return last

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self._poll_s)
            try:
                await self.pump()
            except Exception:
                logger.exception("webhook delivery step failed; retrying")


def _size(payload: Mapping[str, object]) -> int:
    return len(json.dumps(payload).encode())


class AlertService:
    def __init__(
        self,
        store: AlertStore,
        feed: EventFeed,
        paper: PaperBook,
        source: TickerSource,
        clock: Clock,
        sender: WebhookSender,
        tick_s: float = 0.5,
    ) -> None:
        self._store = store
        self._feed = feed
        self._paper = paper
        self._fire_listeners: list[Callable[[str, int], None]] = []
        self._source = source
        self._clock = clock
        self._sender = sender
        self._tick_s = tick_s
        self._alerts: dict[str, PriceAlert] | None = None
        self._hooked = False
        self._watched: set[str] = set()
        self._change_pct: dict[str, Decimal | None] = {}
        self._change_at: dict[str, int] = {}
        self._task: asyncio.Task[None] | None = None

    # alerts

    def alerts(self) -> list[PriceAlert]:
        return sorted(self._cache().values(), key=lambda a: (a.created, a.alert_id))

    async def add(
        self,
        symbol: str,
        condition: str,
        value: Decimal,
        mode: str = "once",
        cooldown_min: int | None = None,
    ) -> PriceAlert:
        await self._paper.ensure_started()
        if symbol not in self._paper.symbols:
            raise unknown_symbol_error(symbol)
        cond, alert_mode, cooldown_ms = check_alert_fields(condition, value, mode, cooldown_min)
        last = self._paper.live.last_price(symbol)
        if last is not None:
            _check_not_passed(symbol, cond, value, last)
        cache = self._cache()
        if len(cache) >= ALERT_LIMIT:
            raise DomainError(
                ErrorInfo(
                    code="alert_limit",
                    message=f"{ALERT_LIMIT} alerts are already active; the limit is {ALERT_LIMIT}.",
                    hint="remove one with set_alerts action=remove first",
                    location="alert",
                )
            )
        alert = PriceAlert(
            alert_id=f"A-{uuid.uuid4().hex[:8]}",
            symbol=symbol,
            condition=cond,
            value=value,
            mode=alert_mode,
            cooldown_ms=cooldown_ms,
            created=self._clock(),
        )
        self._store.add(alert)
        cache[alert.alert_id] = alert
        self._hook()
        await self.sync_watch()
        return alert

    async def remove(self, alert_id: str) -> PriceAlert:
        cache = self._cache()
        alert = cache.get(alert_id)
        if alert is None:
            raise DomainError(
                ErrorInfo(
                    code="alert_not_found",
                    message=f"No alert {alert_id}.",
                    hint="list the alerts with set_alerts action=list",
                    location="alert_id",
                )
            )
        self._store.remove(alert_id)
        del cache[alert_id]
        await self.sync_watch()
        return alert

    def rule(self) -> NotifyRule:
        return self._store.rule() or DEFAULT_RULE

    def set_rule(
        self, kinds: Iterable[str] | None = None, min_severity: str | None = None
    ) -> NotifyRule:
        current = self.rule()
        chosen = current.kinds if kinds is None else parse_kinds(kinds)
        severity = current.min_severity if min_severity is None else parse_severity(min_severity)
        rule = NotifyRule(frozenset(chosen), Severity(severity))
        self._store.set_rule(rule)
        return rule

    def webhook_host(self) -> str | None:
        return webhook_host(self._store.webhook())

    def has_webhook(self) -> bool:
        return self._store.webhook() is not None

    def set_webhook(self, url: str) -> str | None:
        """Admin only. Returns the host, never the full URL."""
        checked = check_webhook_url(url)
        self._store.set_webhook(checked)
        return webhook_host(checked)

    def clear_webhook(self) -> None:
        self._store.set_webhook(None)

    # market checks

    def add_on_fire(self, listener: Callable[[str, int], None]) -> None:
        """Called with the symbol and the time after a price alert fires (agents use it to wake)."""
        self._fire_listeners.append(listener)

    def on_trade(self, trade: PublicTrade) -> None:
        """Called for every public trade after the matchers. Must not await."""
        try:
            now = self._clock()
            for alert in list(self._cache().values()):
                if alert.symbol != trade.symbol or alert.condition not in PRICE_CONDITIONS:
                    continue
                if price_alert_fires(alert, trade.price) and cooldown_passed(alert, now):
                    self._fire(alert, trade.price, now)
        except Exception:
            logger.exception("price alert check failed")

    async def check_changes(self) -> None:
        """The 24 h change of each symbol with a change alert, from the ticker, at most once a
        minute."""
        now = self._clock()
        changes = [a for a in self._cache().values() if a.condition not in PRICE_CONDITIONS]
        for symbol in sorted({a.symbol for a in changes}):
            last = self._change_at.get(symbol)
            if last is None or now - last >= CHANGE_REFRESH_MS:
                try:
                    ticker = await self._source.fetch_ticker(symbol)
                except Exception:
                    logger.warning("ticker for %s failed; retrying later", symbol)
                    continue
                self._change_at[symbol] = now
                self._change_pct[symbol] = ticker.change_pct
            pct = self._change_pct.get(symbol)
            if pct is None:
                continue
            for alert in changes:
                if alert.symbol != symbol or not change_alert_fires(alert, pct):
                    continue
                if cooldown_passed(alert, now):
                    self._fire(alert, pct, now)

    async def sync_watch(self) -> None:
        """Subscribe to the symbols of active price alerts, and only those."""
        wanted = {a.symbol for a in self._cache().values() if a.condition in PRICE_CONDITIONS}
        for symbol in sorted(wanted - self._watched):
            await self._paper.live.watch(symbol)
            self._watched.add(symbol)
        for symbol in sorted(self._watched - wanted):
            await self._paper.live.unwatch(symbol)
            self._watched.discard(symbol)

    # dispatch

    # lifecycle

    async def start(self) -> None:
        """Resume the alerts after a restart, and start the background loop and the sender."""
        self._sender.prime()
        self._sender.start()
        if self._cache():
            try:
                await self._paper.ensure_started()
                self._hook()
                await self.sync_watch()
            except Exception:
                logger.exception("price alerts could not subscribe; they resume on the next tick")
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self._sender.close()

    async def tick(self) -> None:
        self._feed.maintain()
        await self.check_changes()
        if self._watched or any(a.condition in PRICE_CONDITIONS for a in self._cache().values()):
            await self.sync_watch()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._tick_s)
            try:
                await self.tick()
            except Exception:
                logger.exception("alert tick failed")

    # helpers

    def _cache(self) -> dict[str, PriceAlert]:
        if self._alerts is None:
            self._alerts = {a.alert_id: a for a in self._store.alerts()}
        return self._alerts

    def _hook(self) -> None:
        if not self._hooked:
            self._paper.live.add_on_trade(self.on_trade)
            self._hooked = True

    def _fire(self, alert: PriceAlert, observed: Decimal, now: int) -> None:
        event: FeedDraft = alert_draft(alert, observed, now)
        cache = self._cache()
        with self._store.unit():
            if alert.mode is AlertMode.ONCE:
                self._store.remove(alert.alert_id)
            else:
                self._store.mark_fired(alert.alert_id, now)
            self._feed.record([event])
        for listener in self._fire_listeners:
            try:
                listener(alert.symbol, now)
            except Exception:  # a failing listener (an agent session) must not break alerts
                logger.exception("alert fire listener failed")
        if alert.mode is AlertMode.ONCE:
            cache.pop(alert.alert_id, None)
        else:
            cache[alert.alert_id] = replace(alert, last_fired=now)
