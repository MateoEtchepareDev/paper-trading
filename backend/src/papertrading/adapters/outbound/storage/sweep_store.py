"""SqliteSweepStore: parameter sweeps (F22). The runs of a sweep carry its id in runs.sweep_id."""

import json
from typing import Any

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.run_codec import dumps, error_json
from papertrading.application.ports import SweepRow
from papertrading.domain.errors import ErrorInfo

SWEEP_COLUMNS = (
    "sweep_id, strategy, strategy_version, code_hash, symbol, timeframe, period_start, "
    "period_end, settings, params, grid, status, attempts, created, finished, error, run_ids"
)
INTERRUPTED = ErrorInfo(
    code="sweep_interrupted",
    message="The app stopped during the sweep.",
    hint="start the sweep again with run_sweep; its attempts stay counted",
)


def _error_from(text: str | None) -> ErrorInfo | None:
    if text is None:
        return None
    data: dict[str, Any] = json.loads(text)
    return ErrorInfo(
        code=data["code"],
        message=data["message"],
        hint=data["hint"],
        location=data["location"],
        details=dict(data["details"]),
    )


def _row_from(row: Any) -> SweepRow:
    return SweepRow(
        sweep_id=str(row["sweep_id"]),
        strategy=row["strategy"],
        strategy_version=row["strategy_version"],
        code_hash=str(row["code_hash"]),
        symbol=str(row["symbol"]),
        timeframe=str(row["timeframe"]),
        start=int(row["period_start"]),
        end=int(row["period_end"]),
        settings=json.loads(row["settings"]),
        params=json.loads(row["params"]),
        grid=json.loads(row["grid"]),
        status=str(row["status"]),
        attempts=int(row["attempts"]),
        created=int(row["created"]),
        run_ids=json.loads(row["run_ids"]),
        finished=None if row["finished"] is None else int(row["finished"]),
        error=_error_from(row["error"]),
    )


class SqliteSweepStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def save(self, row: SweepRow) -> None:
        values = (
            row.sweep_id,
            row.strategy,
            row.strategy_version,
            row.code_hash,
            row.symbol,
            row.timeframe,
            row.start,
            row.end,
            dumps(row.settings),
            dumps(row.params),
            dumps(row.grid),
            row.status,
            row.attempts,
            row.created,
            row.finished,
            error_json(row.error),
            dumps(row.run_ids),
        )
        marks = ", ".join("?" for _ in values)
        with self._db.transaction() as conn:
            conn.execute(
                f"INSERT INTO sweeps ({SWEEP_COLUMNS}) VALUES ({marks}) "
                "ON CONFLICT (sweep_id) DO UPDATE SET status = excluded.status, "
                "attempts = excluded.attempts, run_ids = excluded.run_ids, "
                "finished = excluded.finished, error = excluded.error",
                values,
            )

    def get(self, sweep_id: str) -> SweepRow | None:
        rows = self._db.query(f"SELECT {SWEEP_COLUMNS} FROM sweeps WHERE sweep_id = ?", (sweep_id,))
        return None if not rows else _row_from(rows[0])

    def recent(self, limit: int) -> list[SweepRow]:
        rows = self._db.query(
            f"SELECT {SWEEP_COLUMNS} FROM sweeps ORDER BY created DESC, sweep_id LIMIT ?", (limit,)
        )
        return [_row_from(row) for row in rows]

    def finish(self, sweep_id: str, status: str, finished: int, error: ErrorInfo | None) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE sweeps SET status = ?, finished = ?, error = ? WHERE sweep_id = ?",
                (status, finished, error_json(error), sweep_id),
            )

    def mark_interrupted(self, finished: int) -> int:
        error = error_json(INTERRUPTED)
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE sweeps SET status = 'failed', finished = ?, error = ? "
                "WHERE status = 'running'",
                (finished, error),
            )
            return cursor.rowcount
