"""SqliteGuardStore: overfitting guard settings, attempts, frozen holdout cutoffs and looks."""

from papertrading.adapters.outbound.storage.database import Database
from papertrading.application.ports import AttemptKey, AttemptRow, LookRow


class SqliteGuardStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get_setting(self, key: str) -> str | None:
        rows = self._db.query("SELECT value FROM guard_settings WHERE key = ?", (key,))
        return None if not rows else str(rows[0]["value"])

    def set_setting(self, key: str, value: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO guard_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def add_attempt(
        self,
        epoch: int,
        key: AttemptKey,
        symbol: str,
        timeframe: str,
        start: int,
        end: int,
        sharpe: float | None,
        run_id: str,
        created: int,
    ) -> None:
        # A repeat changes nothing except a Sharpe that a sweep recorded before its run finished.
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO attempts (epoch, code_hash, params, settings, symbol, "
                "timeframe, period_start, period_end, sharpe, run_id, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (epoch, code_hash, params, settings, symbol, timeframe, "
                "period_start, period_end) DO UPDATE SET sharpe = COALESCE(attempts.sharpe, "
                "excluded.sharpe)",
                (
                    epoch,
                    key.code_hash,
                    key.params,
                    key.settings,
                    symbol,
                    timeframe,
                    start,
                    end,
                    sharpe,
                    run_id,
                    created,
                ),
            )

    def attempts_overlapping(
        self, epoch: int, symbol: str, timeframe: str, start: int, end: int
    ) -> list[AttemptRow]:
        rows = self._db.query(
            "SELECT sharpe, run_id FROM attempts "
            "WHERE epoch = ? AND symbol = ? AND timeframe = ? "
            "AND period_start < ? AND ? < period_end ORDER BY attempt_id",
            (epoch, symbol, timeframe, end, start),
        )
        return [
            AttemptRow(
                sharpe=None if row["sharpe"] is None else float(row["sharpe"]),
                run_id=str(row["run_id"]),
            )
            for row in rows
        ]

    def cutoff_get(self, symbol: str, timeframe: str) -> int | None:
        rows = self._db.query(
            "SELECT cutoff FROM holdout_cutoffs WHERE symbol = ? AND timeframe = ?",
            (symbol, timeframe),
        )
        return None if not rows else int(rows[0]["cutoff"])

    def cutoff_put(self, symbol: str, timeframe: str, cutoff: int, created: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO holdout_cutoffs (symbol, timeframe, cutoff, created) "
                "VALUES (?, ?, ?, ?)",
                (symbol, timeframe, cutoff, created),
            )

    def cutoffs(self) -> list[tuple[str, str, int]]:
        rows = self._db.query(
            "SELECT symbol, timeframe, cutoff FROM holdout_cutoffs ORDER BY symbol, timeframe"
        )
        return [(str(r["symbol"]), str(r["timeframe"]), int(r["cutoff"])) for r in rows]

    def cutoffs_clear(self) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM holdout_cutoffs")

    def look_add(
        self,
        symbol: str,
        timeframe: str,
        cutoff: int,
        key: AttemptKey,
        source_run_id: str,
        holdout_run_id: str,
        created: int,
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO holdout_looks (symbol, timeframe, cutoff, code_hash, params, "
                "settings, source_run_id, holdout_run_id, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    symbol,
                    timeframe,
                    cutoff,
                    key.code_hash,
                    key.params,
                    key.settings,
                    source_run_id,
                    holdout_run_id,
                    created,
                ),
            )

    def looks(self, symbol: str, timeframe: str, cutoff: int) -> list[LookRow]:
        rows = self._db.query(
            "SELECT code_hash, params, settings, source_run_id FROM holdout_looks "
            "WHERE symbol = ? AND timeframe = ? AND cutoff = ? ORDER BY look_id",
            (symbol, timeframe, cutoff),
        )
        return [
            LookRow(
                run_id=str(row["source_run_id"]),
                key=AttemptKey(str(row["code_hash"]), str(row["params"]), str(row["settings"])),
            )
            for row in rows
        ]
