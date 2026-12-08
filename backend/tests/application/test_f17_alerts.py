"""F17 AC3 (price and change alerts) and AC4 (webhook queue against a local HTTP server).

The webhook server is a real `ThreadingHTTPServer` on 127.0.0.1 started by the fixture; its
handler can answer 200, answer 500, or hang until the test releases it. Everything is stopped
when the test ends.
"""

import asyncio
import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal as D
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from application.f17_support import read_feed
from application.paper_support import (
    ZERO_FEES,
    Clock,
    QueueStream,
    book_event,
    catalog_for,
    trade,
)
from papertrading.adapters.outbound.notify.webhook import HttpxNotifier
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.alerts import AlertService, WebhookSender
from papertrading.application.events import EventFeed
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import NotifyError, Ticker
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.live.events import EventKind, draft
from papertrading.domain.models import OrderType, Side

SYMBOL = "BTCUSDT"
MINUTE = 60_000


@dataclass
class FakeTicker:
    change: D | None = None
    calls: int = 0

    async def fetch_ticker(self, symbol: str) -> Ticker:
        self.calls += 1
        return Ticker(symbol, D("100"), self.change, None, None, None)

    async def fetch_tickers(self) -> list[Ticker]:
        return []

    async def fetch_tickers_for(self, symbols: list[str]) -> list[Ticker]:
        self.calls += len(symbols)
        return [Ticker(s, D("100"), self.change, None, None, None) for s in symbols]

    async def fetch_trades(self, symbol: str, limit: int) -> list[PublicTrade]:
        return []


@dataclass
class Rig:
    path: Path
    clock: Clock
    stream: QueueStream
    book: PaperBook
    feed: EventFeed
    alerts: AlertService
    sender: WebhookSender
    ticker: FakeTicker
    trading: Trading
    db: Database


def rig(
    path: Path,
    notifier: object | None = None,
    *,
    min_gap_s: float = 0.0,
    timeout_tries: int = 3,
    clock: Clock | None = None,
) -> Rig:
    now = clock or Clock(1_000_000)
    stream = QueueStream()
    db = Database(path)
    feed_store = SqliteFeedStore(db)
    feed = EventFeed(feed_store, now)

    async def catalog():  # type: ignore[no-untyped-def]
        return await catalog_for({SYMBOL: ZERO_FEES})

    book = PaperBook(SqliteTradingStore(db), lambda: stream, catalog, now, {"USDT": D("10000")})
    sender = WebhookSender(
        notifier or HttpxNotifier(timeout_s=0.5),  # pyright: ignore[reportArgumentType]
        feed,
        feed_store,
        now,
        tries=timeout_tries,
        backoff_s=0.01,
        min_gap_s=min_gap_s,
        poll_s=0.02,
    )
    ticker = FakeTicker()
    alerts = AlertService(feed_store, feed, book, ticker, now, sender, tick_s=0.05)
    sender.prime()  # the cursor starts at the newest event, before the test adds any
    sender.start()
    return Rig(path, now, stream, book, feed, alerts, sender, ticker, Trading(book), db)


async def stop(r: Rig) -> None:
    await r.alerts.close()
    await r.book.close()
    r.db.close()


async def fire_above(r: Rig, level: str = "100") -> None:
    await r.alerts.add(SYMBOL, "price_above", D(level))
    await r.book.live.handle(trade(r.clock.now, str(D(level) + 1), "1"))


# AC3


async def test_price_above_fires_on_the_first_trade_beyond_not_on_a_touch(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        alert = await r.alerts.add(SYMBOL, "price_above", D("100"))
        assert r.stream.subscribed == [SYMBOL]
        await r.book.live.handle(trade(r.clock.now, "100", "1"))
        await r.book.live.handle(trade(r.clock.now, "99.9", "1"))
        assert [e for e in read_feed(r.path) if e.kind == "price_alert"] == []
        await r.book.live.handle(trade(r.clock.now, "100.5", "1"))
        fired = [e for e in read_feed(r.path) if e.kind == "price_alert"]
        assert [(e.severity, e.source) for e in fired] == [("info", alert.alert_id)]
        assert fired[0].message == f"{SYMBOL} traded above 100: last trade 100.5"
        assert r.alerts.alerts() == []
        await r.alerts.tick()
        assert r.stream.subscribed == []
        await r.book.live.handle(trade(r.clock.now, "105", "1"))
        assert len([e for e in read_feed(r.path) if e.kind == "price_alert"]) == 1
    finally:
        await stop(r)


async def test_price_below_fires_below_and_a_repeat_alert_respects_its_cooldown(
    tmp_path: Path,
) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        await r.alerts.add(SYMBOL, "price_below", D("50"), mode="repeat", cooldown_min=60)
        await r.book.live.handle(trade(1_000_000, "49", "1"))
        r.clock.now = 1_000_000 + 30 * MINUTE
        await r.book.live.handle(trade(r.clock.now, "48", "1"))
        r.clock.now = 1_000_000 + 60 * MINUTE
        await r.book.live.handle(trade(r.clock.now, "47", "1"))
        fired = [e for e in read_feed(r.path) if e.kind == "price_alert"]
        assert [e.message for e in fired] == [
            f"{SYMBOL} traded below 50: last trade 49",
            f"{SYMBOL} traded below 50: last trade 47",
        ]
        assert len(r.alerts.alerts()) == 1
    finally:
        await stop(r)


async def test_change_alerts_read_the_ticker_at_most_once_a_minute(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        await r.alerts.add(SYMBOL, "change_up_pct", D("5"))
        r.ticker.change = D("3")
        await r.alerts.check_changes()
        assert r.ticker.calls == 1
        assert [e for e in read_feed(r.path) if e.kind == "price_alert"] == []
        r.ticker.change = D("6.5")
        r.clock.now += 30_000
        await r.alerts.check_changes()
        assert r.ticker.calls == 1
        r.clock.now += 31_000
        await r.alerts.check_changes()
        assert r.ticker.calls == 2
        fired = [e for e in read_feed(r.path) if e.kind == "price_alert"]
        assert len(fired) == 1
        assert fired[0].message == f"{SYMBOL} 24 h change up to 6.5% (alert at 5%)"
        assert r.alerts.alerts() == []
    finally:
        await stop(r)


async def test_change_down_fires_from_the_ticker(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        await r.alerts.add(SYMBOL, "change_down_pct", D("5"))
        r.ticker.change = D("-5.2")
        await r.alerts.check_changes()
        assert [e.kind for e in read_feed(r.path)] == ["price_alert"]
    finally:
        await stop(r)


async def test_the_fifty_first_alert_is_refused_and_bad_values_get_hints(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        for i in range(50):
            await r.alerts.add(SYMBOL, "price_above", D(1_000 + i))
        with pytest.raises(DomainError) as refused:
            await r.alerts.add(SYMBOL, "price_above", D("9999"))
        assert refused.value.info.code == "alert_limit"
        assert "remove" in (refused.value.info.hint or "")
        bad: list[tuple[str, str, str, str]] = [
            ("price_above", "0", "once", "value"),
            ("price_up", "5", "once", "condition"),
            ("change_up_pct", "5000", "once", "value"),
            ("price_above", "5", "sometimes", "mode"),
        ]
        await r.alerts.remove(r.alerts.alerts()[0].alert_id)
        for condition, value, mode, location in bad:
            with pytest.raises(DomainError) as error:
                await r.alerts.add(SYMBOL, condition, D(value), mode)
            assert error.value.info.code == "invalid_request"
            assert error.value.info.location == location
            assert error.value.info.hint
        with pytest.raises(DomainError) as unknown:
            await r.alerts.add("NOPEUSDT", "price_above", D("1"))
        assert unknown.value.info.code == "unknown_symbol"
    finally:
        await stop(r)


# AC4 and the webhook


@dataclass
class LocalWebhook:
    mode: str = "ok"  # ok, fail (500) or hang until released
    posts: list[tuple[float, dict[str, object]]] = field(default_factory=list)
    requests: int = 0
    release: threading.Event = field(default_factory=threading.Event)
    server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.server_address[1]}/hook"


def _handler_for(hook: LocalWebhook) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            hook.requests += 1
            if hook.mode == "hang":
                hook.release.wait(10)
            if hook.mode == "fail":
                self.send_response(500)
                self.end_headers()
                return
            hook.posts.append((time.monotonic(), body))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return None

    return Handler


@pytest.fixture
def webhook() -> Iterator[LocalWebhook]:
    hook = LocalWebhook()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(hook))
    server.daemon_threads = True
    hook.server = server
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield hook
    hook.release.set()
    server.shutdown()
    server.server_close()
    thread.join(5)


async def wait_for(predicate: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


async def test_notifying_kinds_are_posted_with_text_and_content_and_others_are_not(
    tmp_path: Path, webhook: LocalWebhook
) -> None:
    r = rig(tmp_path / "db.sqlite", min_gap_s=0.0)
    try:
        assert r.alerts.set_webhook(webhook.url) == "127.0.0.1"
        await fire_above(r)
        await wait_for(lambda: len(webhook.posts) == 1)
        r.feed.record([draft(EventKind.RISK_STOP, r.clock.now, "L-test0001", "loss hit")])
        await wait_for(lambda: len(webhook.posts) == 2)
        r.feed.record([draft(EventKind.RUN_STARTED, r.clock.now, "L-test0001", "started")])
        await asyncio.sleep(0.2)
        assert len(webhook.posts) == 2
        first = webhook.posts[0][1]
        assert first["text"] == first["content"] == f"{SYMBOL} traded above 100: last trade 101"
        assert first["event"]["kind"] == "price_alert"  # type: ignore[index]
        assert webhook.posts[1][1]["text"] == "loss hit"
    finally:
        await stop(r)


async def test_three_failed_tries_write_webhook_failed_which_is_never_posted(
    tmp_path: Path, webhook: LocalWebhook
) -> None:
    webhook.mode = "fail"
    r = rig(tmp_path / "db.sqlite", timeout_tries=3)
    try:
        r.alerts.set_webhook(webhook.url)
        await fire_above(r)
        await wait_for(lambda: any(e.kind == "webhook_failed" for e in read_feed(r.path)))
        assert webhook.requests == 3
        await asyncio.sleep(0.1)
        assert webhook.requests == 3, "webhook_failed must not trigger another post"
        failed = [e for e in read_feed(r.path) if e.kind == "webhook_failed"]
        assert [(e.severity, e.source) for e in failed] == [("warning", "system")]
        assert webhook.url not in failed[0].message
        assert "HTTP 500" in failed[0].message
    finally:
        await stop(r)


async def test_extra_messages_wait_one_second_and_go_out_as_one_batch(
    tmp_path: Path, webhook: LocalWebhook
) -> None:
    r = rig(tmp_path / "db.sqlite", min_gap_s=0.4)
    try:
        r.alerts.set_webhook(webhook.url)
        r.feed.record([draft(EventKind.RISK_STOP, r.clock.now, "L-a", "first")])
        await wait_for(lambda: len(webhook.posts) == 1)
        r.feed.record(
            [
                draft(EventKind.RISK_STOP, r.clock.now, "L-a", "second"),
                draft(EventKind.RISK_STOP, r.clock.now, "L-a", "third"),
            ]
        )
        await wait_for(lambda: len(webhook.posts) == 2)
        (t1, _), (t2, second) = webhook.posts
        assert t2 - t1 >= 0.38
        batch = second["event"]["batch"]  # type: ignore[index]
        assert [e["message"] for e in batch] == ["second", "third"]  # type: ignore[index]
        assert "second" in str(second["text"]) and "third" in str(second["text"])
    finally:
        await stop(r)


async def test_a_hanging_webhook_never_blocks_a_fill(tmp_path: Path, webhook: LocalWebhook) -> None:
    webhook.mode = "hang"
    r = rig(tmp_path / "db.sqlite", notifier=HttpxNotifier(timeout_s=3.0))
    try:
        r.alerts.set_webhook(webhook.url)
        await r.book.ensure_started()
        await r.book.live.handle(book_event(r.clock.now, [("100", "10")], [("99", "10")]))
        r.feed.record([draft(EventKind.RISK_STOP, r.clock.now, "L-hang", "stop")])
        await wait_for(lambda: webhook.requests == 1)
        started = time.monotonic()
        await r.trading.place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("0.5")))
        assert time.monotonic() - started < 1.0
        assert len(r.book.account.fills()) == 1
        assert any(e.kind == "order_filled" for e in read_feed(r.path))
        assert webhook.posts == []
    finally:
        await stop(r)


async def test_events_before_a_webhook_is_set_are_not_replayed(
    tmp_path: Path, webhook: LocalWebhook
) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        await fire_above(r)
        await asyncio.sleep(0.3)  # with no webhook, the pump moves the cursor past the event
        r.alerts.set_webhook(webhook.url)
        await asyncio.sleep(0.3)
        assert webhook.posts == []
    finally:
        await stop(r)


async def test_webhook_urls_must_be_http_and_show_only_the_host(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        for bad in ("ftp://example.com/x", "https://user:pw@example.com/x", "not a url", ""):
            with pytest.raises(DomainError) as error:
                r.alerts.set_webhook(bad)
            assert error.value.info.code == "invalid_request"
            assert error.value.info.hint
        assert r.alerts.set_webhook("https://hooks.example.com/services/SECRET") == (
            "hooks.example.com"
        )
        assert r.alerts.webhook_host() == "hooks.example.com"
        r.alerts.clear_webhook()
        assert r.alerts.webhook_host() is None
    finally:
        await stop(r)


async def test_closing_the_sender_leaves_no_task_behind(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    r.sender.start()
    await r.sender.close()
    assert r.sender.running is False
    r.db.close()


def test_notify_error_carries_a_short_reason() -> None:
    error = NotifyError("timeout")
    assert error.reason == "timeout" and str(error) == "timeout"


async def test_fire_listeners_get_the_symbol_once_and_a_failing_one_breaks_nothing(
    tmp_path: Path,
) -> None:
    """Lead (F31): agent sessions wake through add_on_fire; a listener error must not stop
    the alert from being removed or later listeners from running."""
    r = rig(tmp_path / "db.sqlite")
    calls: list[tuple[str, int]] = []

    def broken(symbol: str, now: int) -> None:
        raise RuntimeError("listener failed")

    r.alerts.add_on_fire(broken)
    r.alerts.add_on_fire(lambda symbol, now: calls.append((symbol, now)))
    try:
        await r.alerts.add(SYMBOL, "price_above", D("100"))
        await r.book.live.handle(trade(r.clock.now, "100.5", "1"))
        assert calls == [(SYMBOL, r.clock.now)]
        assert r.alerts.alerts() == []
        await r.book.live.handle(trade(r.clock.now, "101", "1"))
        assert len(calls) == 1
    finally:
        await stop(r)
