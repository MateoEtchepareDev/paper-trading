"""Ranges already asked from a venue, per (venue, symbol, timeframe), as merged intervals. A range
that came back empty (a holiday, or no trade) is still remembered, so it is not fetched again."""

from collections.abc import Iterable

from papertrading.adapters.outbound.storage.database import Database

_SELECT = (
    "SELECT start_ms, end_ms FROM fetched_ranges "
    "WHERE venue = ? AND symbol = ? AND timeframe = ? ORDER BY start_ms"
)


def merge_ranges(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sorted half-open intervals with the overlapping and touching ones joined."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


class SqliteFetchedRanges:
    def __init__(self, db: Database) -> None:
        self._db = db

    def fetched(self, venue: str, symbol: str, timeframe: str) -> list[tuple[int, int]]:
        rows = self._db.query(_SELECT, (venue, symbol, timeframe))
        return [(int(row["start_ms"]), int(row["end_ms"])) for row in rows]

    def mark_fetched(self, venue: str, symbol: str, timeframe: str, start: int, end: int) -> None:
        if end <= start:
            return
        with self._db.transaction() as conn:
            rows = conn.execute(_SELECT, (venue, symbol, timeframe)).fetchall()
            spans = merge_ranges([(start, end), *((r["start_ms"], r["end_ms"]) for r in rows)])
            conn.execute(
                "DELETE FROM fetched_ranges WHERE venue = ? AND symbol = ? AND timeframe = ?",
                (venue, symbol, timeframe),
            )
            conn.executemany(
                "INSERT INTO fetched_ranges (venue, symbol, timeframe, start_ms, end_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                [(venue, symbol, timeframe, s, e) for s, e in spans],
            )
