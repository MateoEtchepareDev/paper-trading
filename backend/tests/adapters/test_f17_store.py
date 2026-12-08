"""F17 AC2 (paging with since_id under concurrent writes, filters, output limits) and AC7
(retention keeps the newest events and the cursor keeps increasing). Migration 6 is checked too."""

from pathlib import Path

from application.paper_support import Clock

from papertrading.adapters.outbound.storage.database import SCHEMA_VERSION, Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.application.events import RETENTION, EventFeed
from papertrading.domain.live.events import EventKind, FeedDraft, Severity, draft


def _drafts(n: int, start: int = 0) -> list[FeedDraft]:
    out: list[FeedDraft] = []
    for i in range(start, start + n):
        if i % 3 == 0:
            out.append(draft(EventKind.ORDER_FILLED, 1_000 + i, "paper", f"fill {i}"))
        elif i % 3 == 1:
            out.append(draft(EventKind.RISK_STOP, 1_000 + i, "L-aaaa0001", f"stop {i}"))
        else:
            out.append(draft(EventKind.GAP, 1_000 + i, "L-bbbb0002", f"gap {i}"))
    return out


def _feed(path: Path, clock: Clock | None = None, retention: int = RETENTION) -> EventFeed:
    return EventFeed(SqliteFeedStore(Database(path)), clock or Clock(1_000), retention)


def test_migration_six_creates_the_feed_and_alert_tables(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite")
    assert db.schema_version() == SCHEMA_VERSION == 13
    names = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"events", "price_alerts"} <= names


def test_paging_with_since_id_has_no_gaps_or_repeats_under_concurrent_writes(
    tmp_path: Path,
) -> None:
    feed = _feed(tmp_path / "db.sqlite")
    feed.record(_drafts(250))
    seen: list[int] = []
    cursor = 0
    writes = 0
    while True:
        page = feed.page(cursor, None, None, None, 30)
        if not page.events:
            break
        seen.extend(e.id for e in page.events)
        cursor = page.next_since_id
        if writes < 5:  # a writer keeps adding events between the reads
            feed.record(_drafts(7, start=1_000 + writes * 7))
            writes += 1
    everything = [e.id for e in feed.page(0, None, None, None, 100).events]
    assert seen == sorted(set(seen)), "ids must come out in order, once each"
    assert len(seen) == len(set(seen))
    assert seen[:250] == list(range(1, 251))
    assert seen == list(range(1, len(seen) + 1))
    assert seen[-1] == cursor
    assert len(seen) == 250 + 35
    assert everything == list(range(1, 101))


def test_without_since_id_the_newest_events_come_back_oldest_first(tmp_path: Path) -> None:
    feed = _feed(tmp_path / "db.sqlite")
    feed.record(_drafts(40))
    page = feed.page(None, None, None, None, 5)
    assert [e.id for e in page.events] == [36, 37, 38, 39, 40]
    assert page.next_since_id == 40


def test_filters_by_kind_source_and_severity_keep_paging_correct(tmp_path: Path) -> None:
    feed = _feed(tmp_path / "db.sqlite")
    feed.record(_drafts(30))
    fills = feed.page(0, frozenset({"order_filled"}), None, None, 100)
    assert [e.kind for e in fills.events] == ["order_filled"] * 10
    run = feed.page(0, None, "L-aaaa0001", None, 100)
    assert {e.source for e in run.events} == {"L-aaaa0001"} and len(run.events) == 10
    warnings = feed.page(0, None, None, Severity.WARNING, 100)
    assert {e.kind for e in warnings.events} == {"risk_stop", "gap"}
    critical = feed.page(0, None, None, Severity.CRITICAL, 100)
    assert critical.events == [] and critical.next_since_id == 0
    combined = feed.page(0, frozenset({"gap"}), "L-bbbb0002", Severity.INFO, 4)
    assert [e.id for e in combined.events] == [3, 6, 9, 12]
    assert combined.next_since_id == 12


def test_output_limit_is_clamped_to_one_hundred(tmp_path: Path) -> None:
    feed = _feed(tmp_path / "db.sqlite")
    feed.record(_drafts(150))
    assert len(feed.page(0, None, None, None, 500).events) == 100
    assert len(feed.page(None, None, None, None, 500).events) == 100
    assert len(feed.page(0, None, None, None, 0).events) == 1


def test_retention_keeps_the_newest_and_the_cursor_keeps_increasing(tmp_path: Path) -> None:
    clock = Clock(1_000)
    feed = _feed(tmp_path / "db.sqlite", clock, retention=5)
    feed.record(_drafts(12))
    assert feed.maintain() == 7
    assert [e.id for e in feed.page(0, None, None, None, 100).events] == [8, 9, 10, 11, 12]
    assert feed.maintain() == 0, "at most once a day"
    feed.record(_drafts(1))
    assert feed.latest_id() == 13
    clock.now += 86_400_000
    feed.record(_drafts(1))
    assert feed.maintain() == 2
    assert [e.id for e in feed.page(0, None, None, None, 100).events] == [10, 11, 12, 13, 14]


def test_default_retention_is_one_hundred_thousand_events(tmp_path: Path) -> None:
    assert RETENTION == 100_000
    clock = Clock(1_000)
    feed = _feed(tmp_path / "db.sqlite", clock)
    feed.record(_drafts(100_010))
    assert feed.maintain() == 10
    assert feed.latest_id() == 100_010
    assert feed.page(0, None, None, None, 1).events[0].id == 11
    feed.record(_drafts(1))
    assert feed.latest_id() == 100_011
