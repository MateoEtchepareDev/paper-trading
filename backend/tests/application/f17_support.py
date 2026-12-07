"""Helpers for the F17 tests: the feed read back from disk, and a feed store on the same file."""

from collections.abc import Callable
from pathlib import Path

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.application.events import EventFeed
from papertrading.application.ports import FeedEvent


def open_feed(path: Path, clock: Callable[[], int]) -> EventFeed:
    return EventFeed(SqliteFeedStore(Database(path)), clock)


def read_feed(path: Path) -> list[FeedEvent]:
    db = Database(path)
    try:
        return SqliteFeedStore(db).tail(None, None, 0, 100_000)
    finally:
        db.close()


def of_source(events: list[FeedEvent], source: str) -> list[FeedEvent]:
    return [e for e in events if e.source == source]
