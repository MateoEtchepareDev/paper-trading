"""SqliteReplayStore: bar replay sessions and their ordered events (F27)."""

from collections.abc import Sequence
from typing import Any

from papertrading.adapters.outbound.storage.database import Database
from papertrading.application.ports import ReplayEvent, ReplayRow

SESSION_COLUMNS = (
    "replay_id, symbol, timeframe, period_start, period_end, initial_quote, bar_magnifier, "
    "status, created, stopped, run_id, revealed"
)


def _row_from(row: Any) -> ReplayRow:
    return ReplayRow(
        replay_id=str(row["replay_id"]),
        symbol=str(row["symbol"]),
        timeframe=str(row["timeframe"]),
        start=int(row["period_start"]),
        end=int(row["period_end"]),
        initial_quote=str(row["initial_quote"]),
        bar_magnifier=bool(row["bar_magnifier"]),
        status=str(row["status"]),
        created=int(row["created"]),
        revealed=int(row["revealed"]),
        stopped=None if row["stopped"] is None else int(row["stopped"]),
        run_id=row["run_id"],
    )


class SqliteReplayStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, row: ReplayRow, events: Sequence[ReplayEvent]) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                f"INSERT INTO replay_sessions ({SESSION_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row.replay_id,
                    row.symbol,
                    row.timeframe,
                    row.start,
                    row.end,
                    row.initial_quote,
                    int(row.bar_magnifier),
                    row.status,
                    row.created,
                    row.stopped,
                    row.run_id,
                    row.revealed,
                ),
            )
            self._append(conn, row.replay_id, events)

    def get(self, replay_id: str) -> ReplayRow | None:
        rows = self._db.query(
            f"SELECT {SESSION_COLUMNS} FROM replay_sessions WHERE replay_id = ?", (replay_id,)
        )
        return None if not rows else _row_from(rows[0])

    def events(self, replay_id: str) -> list[ReplayEvent]:
        rows = self._db.query(
            "SELECT kind, payload FROM replay_events WHERE replay_id = ? ORDER BY seq",
            (replay_id,),
        )
        return [ReplayEvent(kind=str(row["kind"]), payload=str(row["payload"])) for row in rows]

    def open_count(self) -> int:
        rows = self._db.query("SELECT COUNT(*) AS n FROM replay_sessions WHERE status = 'open'")
        return int(rows[0]["n"])

    def append(self, replay_id: str, events: Sequence[ReplayEvent], revealed: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE replay_sessions SET revealed = ? WHERE replay_id = ?",
                (revealed, replay_id),
            )
            self._append(conn, replay_id, events)

    def stop(
        self, replay_id: str, events: Sequence[ReplayEvent], run_id: str, stopped: int
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE replay_sessions SET status = 'stopped', run_id = ?, stopped = ? "
                "WHERE replay_id = ?",
                (run_id, stopped, replay_id),
            )
            self._append(conn, replay_id, events)

    def _append(self, conn: Any, replay_id: str, events: Sequence[ReplayEvent]) -> None:
        for event in events:
            conn.execute(
                "INSERT INTO replay_events (replay_id, seq, kind, payload) VALUES (?, "
                "(SELECT COALESCE(MAX(seq), 0) + 1 FROM replay_events WHERE replay_id = ?), "
                "?, ?)",
                (replay_id, replay_id, event.kind, event.payload),
            )
