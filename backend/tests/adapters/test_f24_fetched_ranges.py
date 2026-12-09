"""Fetched ranges in SQLite: merged half-open intervals per (venue, symbol, timeframe)."""

from pathlib import Path

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.fetched_ranges import SqliteFetchedRanges, merge_ranges


def test_merge_joins_overlapping_and_touching_spans() -> None:
    assert merge_ranges([(20, 30), (0, 10), (10, 15), (14, 18)]) == [(0, 18), (20, 30)]


def test_marks_are_merged_per_venue_symbol_and_timeframe(tmp_path: Path) -> None:
    store = SqliteFetchedRanges(Database(tmp_path / "db.sqlite"))
    store.mark_fetched("yahoo", "SPY", "1d", 0, 10)
    store.mark_fetched("yahoo", "SPY", "1d", 10, 20)
    store.mark_fetched("yahoo", "SPY", "1d", 30, 40)
    assert store.fetched("yahoo", "SPY", "1d") == [(0, 20), (30, 40)]
    assert store.fetched("yahoo", "SPY", "1h") == []
    assert store.fetched("binance", "SPY", "1d") == []


def test_marks_survive_a_reopen(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    SqliteFetchedRanges(Database(path)).mark_fetched("binance", "BTCUSDT", "1h", 5, 9)
    reopened = SqliteFetchedRanges(Database(path))
    assert reopened.fetched("binance", "BTCUSDT", "1h") == [(5, 9)]
