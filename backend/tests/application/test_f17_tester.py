"""F17 tester: exactly-once under a crash, webhook delivery semantics (crash, credentials, schemes,
flood, burst), price alert edge cases, and get_events edge cases.

Reuses the rig, the local webhook server and the fake ticker of test_f17_alerts, and the crash
approach and harness of test_f16_tester / test_f16_live."""

import asyncio
import json
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from application.f17_support import read_feed
from application.paper_support import Clock, book_event, trade
from application.test_f16_live import FakeCandles, build, closed_at, request
from application.test_f16_tester import Crash, buy_one_at_600, reopen
from application.test_f17_alerts import LocalWebhook, rig, stop, webhook  # noqa: F401
from papertrading.adapters.inbound.mcp.event_tools import EventTools
from papertrading.adapters.outbound.notify.webhook import HttpxNotifier
from papertrading.application.alerts import check_webhook_url
from papertrading.domain.errors import DomainError
from papertrading.domain.live.events import EventKind, draft
from papertrading.domain.live.risk import RiskStops

SYMBOL = "BTCUSDT"
MINUTE = 60_000


# 1. Exactly once: a risk stop with a crash before its commit


async def test_crash_before_risk_stop_commit_leaves_exactly_one_risk_stop(tmp_path: Path) -> None:
    feed = FakeCandles({601: 90.0, 602: 90.0})
    h = await build(tmp_path, buy_one_at_600(), feed=feed)
    try:
        run_id = (
            await h.control.start(request(stops=RiskStops(stop_loss_pct=D("5"))))
        ).record.config.run_id
        await h.tick(600)
        original = h.live_store.commit

        def crash_on_stop(change: Any) -> None:
            if change.state.status == "stopped":
                raise Crash()
            original(change)

        h.live_store.commit = crash_on_stop
        with pytest.raises(Crash):
            await h.tick(601, ask="90.5", bid="90")
        # the crashed commit rolled back with its event: no risk_stop exists yet
        assert [e.kind for e in read_feed(tmp_path / "db.sqlite") if e.source == run_id] == [
            "run_started",
            "order_filled",
        ]
    finally:
        await h.close()

    book, control = await reopen(tmp_path, h.clock, FakeCandles({601: 90.0, 602: 90.0}))
    try:
        await book.ensure_started()
        await control.recover()
        await book.live.handle(book_event(closed_at(602), [("90", "1000")], [("90", "1000")]))
        view = await control.view(run_id)
        if view.record.state.status == "running":
            h.clock.now = closed_at(602)
            await control.poll_all()
    finally:
        await control.close()
        await book.close()

    events = read_feed(tmp_path / "db.sqlite")
    ids = [e.id for e in events]
    assert ids == sorted(set(ids)), "feed ids must be unique and in commit order"
    run_events = [e for e in events if e.source == run_id]
    # the stop's forced SELL is its own fill, committed after the risk_stop event
    assert [e.kind for e in run_events] == [
        "run_started",
        "order_filled",
        "risk_stop",
        "order_filled",
    ]
    assert [e.kind for e in events].count("risk_stop") == 1


# 2. Webhook delivery semantics


def _batch_len(payload: dict[str, Any]) -> int:
    event = payload["event"]
    return len(event["batch"]) if "batch" in event else 1


def _sent_ids(payloads: list[dict[str, Any]]) -> list[int]:
    ids: list[int] = []
    for payload in payloads:
        event = payload["event"]
        if "batch" in event:
            ids.extend(int(e["id"]) for e in event["batch"])
        else:
            ids.append(int(event["id"]))
    return ids


class Recording:
    """Wraps the real HTTP notifier and records each body's size and content."""

    def __init__(self) -> None:
        self.inner = HttpxNotifier(timeout_s=2.0)
        self.sizes: list[int] = []
        self.payloads: list[dict[str, Any]] = []

    async def post(self, url: str, payload: Any) -> None:
        self.sizes.append(len(json.dumps(payload).encode()))
        self.payloads.append(dict(payload))
        await self.inner.post(url, payload)


async def test_event_committed_then_crash_before_post_is_posted_once_after_restart(
    tmp_path: Path,
    webhook: LocalWebhook,  # noqa: F811
) -> None:
    path = tmp_path / "db.sqlite"
    r = rig(path)
    r.alerts.set_webhook(webhook.url)
    r.feed.record([draft(EventKind.RISK_STOP, r.clock.now, "L-crash001", "stop before crash")])
    await r.alerts.close()  # the crash: the sender task dies before its first POST
    await r.book.close()
    r.db.close()
    assert webhook.requests == 0
    assert [e.kind for e in read_feed(path)] == ["risk_stop"]

    again = rig(path)
    try:
        for _ in range(250):
            if webhook.requests >= 1:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.3)
        assert webhook.requests == 1, "the event must be posted exactly once after restart"
        bodies = [str(body["event"]) for _, body in webhook.posts]
        assert any("stop before crash" in body for body in bodies)
        assert [e.kind for e in read_feed(path)] == ["risk_stop"]
    finally:
        await stop(again)


BAD_URLS = [
    "https://user:pass@hooks.example.com/x",
    "https://user@hooks.example.com/x",
    "https://:pass@hooks.example.com/x",
    "file:///etc/passwd",
    "file://hooks.example.com/x",
    "ftp://hooks.example.com/x",
    "javascript:alert(1)",
    "data:text/plain,hi",
    "https://hooks.example.com:99999/x",
]


@pytest.mark.parametrize("bad", BAD_URLS)
def test_credentials_and_non_http_schemes_are_refused_without_echo(bad: str) -> None:
    with pytest.raises(DomainError) as error:
        check_webhook_url(bad)
    info = error.value.info
    assert info.code == "invalid_request"
    assert info.hint
    assert "pass" not in info.message and "/etc" not in info.message


async def test_mcp_and_listing_show_only_the_host(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        r.alerts.set_webhook("https://hooks.example.com/services/SECRETPATH?token=QUERYSECRET")
        tools = EventTools(r.feed, r.alerts)
        listing = (await tools.set_alerts(action="list")).content[0].text  # type: ignore[attr-defined]
        feed_text = (await tools.get_events()).content[0].text  # type: ignore[attr-defined]
        for text in (listing, feed_text):
            assert "SECRETPATH" not in text and "QUERYSECRET" not in text
            assert "token=" not in text
        assert "webhook: set (hooks.example.com)" in listing
    finally:
        await stop(r)


async def test_flood_200_events_is_posted_in_batches_of_at_most_50(
    tmp_path: Path,
    webhook: LocalWebhook,  # noqa: F811
) -> None:
    notifier = Recording()
    r = rig(tmp_path / "db.sqlite", notifier=notifier, min_gap_s=1.0)  # type: ignore[arg-type]
    try:
        r.alerts.set_webhook(webhook.url)
        for i in range(200):
            message = f"stop {i:03d} " + "x" * 140
            r.feed.record([draft(EventKind.RISK_STOP, r.clock.now, "L-flood001", message)])
            await asyncio.sleep(0.01)

        def delivered() -> int:
            return len(_sent_ids(notifier.payloads))

        for _ in range(500):
            if delivered() >= 200:
                break
            await asyncio.sleep(0.02)
        feed_ids = sorted(e.id for e in read_feed(r.path) if e.kind == "risk_stop")
        sent = _sent_ids(notifier.payloads)
        print(f"\nflood: posts={len(notifier.payloads)} sizes={notifier.sizes}")
        assert len(feed_ids) == 200
        assert sorted(sent) == feed_ids, "an id is missing or repeated across batches"
        assert len(notifier.payloads) >= 4, "200 events need at least 4 POSTs of 50"
        assert max(_batch_len(p) for p in notifier.payloads) <= 50
        assert max(notifier.sizes) < 64 * 1024
    finally:
        await stop(r)


async def test_burst_of_1000_events_is_delivered_in_capped_posts(
    tmp_path: Path,
    webhook: LocalWebhook,  # noqa: F811
) -> None:
    notifier = Recording()
    r = rig(tmp_path / "db.sqlite", notifier=notifier, min_gap_s=1.0)  # type: ignore[arg-type]
    try:
        r.alerts.set_webhook(webhook.url)
        r.feed.record(
            [
                draft(EventKind.RISK_STOP, r.clock.now, "L-burst001", f"stop {i:04d} " + "x" * 140)
                for i in range(1000)
            ]
        )
        for _ in range(2500):  # about 20 posts at one per second
            if len(_sent_ids(notifier.payloads)) >= 1000:
                break
            await asyncio.sleep(0.02)
        feed_ids = sorted(e.id for e in read_feed(r.path) if e.kind == "risk_stop")
        sent = _sent_ids(notifier.payloads)
        print(f"\nburst: posts={len(notifier.payloads)} max_bytes={max(notifier.sizes)}")
        assert len(feed_ids) == 1000
        assert sorted(sent) == feed_ids, "an id is missing or repeated across batches"
        assert max(notifier.sizes) < 64 * 1024
        assert max(_batch_len(p) for p in notifier.payloads) <= 50
    finally:
        await stop(r)


# 4. Price alert edge cases


async def test_two_alerts_on_one_symbol_both_fire_on_one_trade_in_creation_order(
    tmp_path: Path,
) -> None:
    clock = Clock(1_000_000)
    r = rig(tmp_path / "db.sqlite", clock=clock)
    try:
        first = await r.alerts.add(SYMBOL, "price_above", D("100"))
        clock.now += 1
        second = await r.alerts.add(SYMBOL, "price_above", D("100.5"))
        await r.book.live.handle(trade(clock.now, "101", "1"))
        fired = [e for e in read_feed(r.path) if e.kind == "price_alert"]
        assert [e.source for e in fired] == [first.alert_id, second.alert_id]
        assert r.alerts.alerts() == []
    finally:
        await stop(r)


async def test_removing_a_repeat_alert_during_its_cooldown_stops_it(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        alert = await r.alerts.add(SYMBOL, "price_below", D("50"), mode="repeat", cooldown_min=60)
        await r.book.live.handle(trade(r.clock.now, "49", "1"))
        await r.alerts.remove(alert.alert_id)
        r.clock.now += 10 * MINUTE
        await r.book.live.handle(trade(r.clock.now, "48", "1"))
        fired = [e for e in read_feed(r.path) if e.kind == "price_alert"]
        assert len(fired) == 1
        assert r.alerts.alerts() == []
    finally:
        await stop(r)


async def test_alert_on_an_unknown_symbol_gets_a_hint(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        with pytest.raises(DomainError) as error:
            await r.alerts.add("NOPEUSDT", "price_above", D("1"))
        info = error.value.info
        print(f"\nunknown symbol hint: {info.hint!r}")
        assert info.code == "unknown_symbol"
        assert info.hint
    finally:
        await stop(r)


async def test_price_above_at_or_below_the_last_price_is_refused_with_a_hint(
    tmp_path: Path,
) -> None:
    # Changed by lead decision 3: an alert the last trade has already passed would fire for no
    # new cross, so creation is refused with invalid_request and a hint.
    r = rig(tmp_path / "db.sqlite")
    try:
        await r.book.ensure_started()
        await r.book.live.handle(trade(r.clock.now, "110", "1"))
        with pytest.raises(DomainError) as refused:
            await r.alerts.add(SYMBOL, "price_above", D("100"))
        info = refused.value.info
        assert info.code == "invalid_request"
        assert info.hint is not None and "price_below" in info.hint
        assert r.alerts.alerts() == []
        await r.alerts.add(SYMBOL, "price_above", D("120"))  # above the last price: accepted
        assert len(r.alerts.alerts()) == 1
    finally:
        await stop(r)


async def test_fifty_active_plus_one_fired_frees_a_slot(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        for i in range(50):
            await r.alerts.add(SYMBOL, "price_above", D(1_000 + i))
        await r.book.live.handle(trade(r.clock.now, "1000.5", "1"))  # fires only the 1000 level
        assert len(r.alerts.alerts()) == 49
        await r.alerts.add(SYMBOL, "price_above", D("9999"))
        assert len(r.alerts.alerts()) == 50
        with pytest.raises(DomainError) as refused:
            await r.alerts.add(SYMBOL, "price_above", D("9998"))
        assert refused.value.info.code == "alert_limit"
    finally:
        await stop(r)


# 5. get_events


async def test_get_events_edge_inputs(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        r.feed.record([draft(EventKind.RISK_STOP, r.clock.now, "L-get0001", "one")])
        tools = EventTools(r.feed, r.alerts)
        beyond = await tools.get_events(since_id=9999)
        print(f"\nsince_id=9999: {beyond.content[0].text!r}")  # type: ignore[attr-defined]
        assert beyond.structuredContent == {"events": [], "next_since_id": 9999}  # type: ignore[attr-defined]
        negative = await tools.get_events(since_id=-5)
        print(f"since_id=-5: isError={negative.isError} text={negative.content[0].text!r}")  # type: ignore[attr-defined]
        assert negative.isError
        assert "invalid_request" in negative.content[0].text  # type: ignore[attr-defined]
        unknown = await tools.get_events(kinds="risk_stop,nope")
        text = unknown.content[0].text  # type: ignore[attr-defined]
        print(f"unknown kind: isError={unknown.isError} text={text!r}")
        assert unknown.isError
        assert "use kinds from" in text and "risk_stop" in text
    finally:
        await stop(r)


async def test_get_events_output_size_at_limit_100(tmp_path: Path) -> None:
    r = rig(tmp_path / "db.sqlite")
    try:
        r.feed.record(
            [draft(EventKind.RISK_STOP, r.clock.now, "L-size0001", "m" * 300) for _ in range(120)]
        )
        tools = EventTools(r.feed, r.alerts)
        for limit in (30, 100, 500):
            text = (await tools.get_events(limit=limit)).content[0].text  # type: ignore[attr-defined]
            lines = text.splitlines()
            widest = max(map(len, lines))
            print(f"\nlimit={limit}: lines={len(lines)} chars={len(text)} max_line={widest}")
        default = (await tools.get_events()).content[0].text  # type: ignore[attr-defined]
        assert len(default.splitlines()) == 21  # default limit 20, and the footer
        text = (await tools.get_events(limit=100)).content[0].text  # type: ignore[attr-defined]
        lines = text.splitlines()
        assert len(text) <= 4000, "the whole text is capped at 4,000 characters"
        assert all(len(line) <= 140 for line in lines), "each line is cut to 140 characters"
        last_shown = int(lines[-2].split()[0][1:])
        assert lines[-1] == f"next since_id={last_shown}", (
            "the footer points at the last line shown"
        )
    finally:
        await stop(r)
