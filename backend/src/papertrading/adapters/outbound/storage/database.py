"""SQLite connection (WAL, one lock for the worker threads) and numbered schema migrations."""

import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE code (
            hash TEXT PRIMARY KEY,
            body TEXT NOT NULL
        )""",
        """CREATE TABLE strategies (
            name TEXT NOT NULL,
            version INTEGER NOT NULL,
            code_hash TEXT NOT NULL REFERENCES code(hash),
            note TEXT,
            saved_at INTEGER NOT NULL,
            PRIMARY KEY (name, version)
        )""",
        """CREATE TABLE runs (
            run_id TEXT PRIMARY KEY,
            created INTEGER NOT NULL,
            status TEXT NOT NULL,
            strategy TEXT,
            strategy_version INTEGER,
            code_hash TEXT NOT NULL REFERENCES code(hash),
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            period_start INTEGER NOT NULL,
            period_end INTEGER NOT NULL,
            params TEXT NOT NULL,
            initial_quote TEXT NOT NULL,
            slippage_bps TEXT NOT NULL,
            max_volume_pct TEXT,
            seed INTEGER NOT NULL,
            name TEXT,
            quote_asset TEXT NOT NULL,
            bars INTEGER NOT NULL,
            fingerprint TEXT,
            gaps TEXT NOT NULL,
            warnings TEXT NOT NULL,
            error TEXT,
            timings TEXT NOT NULL,
            total_return_pct REAL,
            buy_and_hold_return_pct REAL,
            max_drawdown_pct REAL,
            sharpe REAL,
            sortino REAL,
            calmar REAL,
            round_trips INTEGER,
            win_rate_pct REAL,
            profit_factor REAL,
            warnings_count INTEGER NOT NULL
        )""",
        """CREATE TABLE run_details (
            run_id TEXT PRIMARY KEY REFERENCES runs(run_id),
            body BLOB NOT NULL
        )""",
        "CREATE INDEX runs_created ON runs(created)",
        "CREATE INDEX runs_symbol ON runs(symbol, timeframe)",
        "CREATE INDEX runs_strategy ON runs(strategy, strategy_version)",
        "CREATE INDEX runs_status ON runs(status)",
        "CREATE INDEX strategies_code ON strategies(code_hash)",
    ),
    (
        "ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'backtest'",
        "ALTER TABLE runs ADD COLUMN source_run_id TEXT",
        "ALTER TABLE runs ADD COLUMN deflated_sharpe REAL",
        "ALTER TABLE runs ADD COLUMN attempts INTEGER",
        "CREATE INDEX runs_deflated ON runs(deflated_sharpe)",
        """CREATE TABLE guard_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )""",
        """CREATE TABLE attempts (
            attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
            epoch INTEGER NOT NULL,
            code_hash TEXT NOT NULL,
            params TEXT NOT NULL,
            settings TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            period_start INTEGER NOT NULL,
            period_end INTEGER NOT NULL,
            sharpe REAL,
            run_id TEXT NOT NULL,
            created INTEGER NOT NULL,
            UNIQUE (epoch, code_hash, params, settings, symbol, timeframe, period_start, period_end)
        )""",
        "CREATE INDEX attempts_market ON attempts(epoch, symbol, timeframe, period_start)",
        """CREATE TABLE holdout_cutoffs (
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            cutoff INTEGER NOT NULL,
            created INTEGER NOT NULL,
            PRIMARY KEY (symbol, timeframe)
        )""",
        """CREATE TABLE holdout_looks (
            look_id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            cutoff INTEGER NOT NULL,
            code_hash TEXT NOT NULL,
            params TEXT NOT NULL,
            settings TEXT NOT NULL,
            source_run_id TEXT NOT NULL,
            holdout_run_id TEXT NOT NULL,
            created INTEGER NOT NULL
        )""",
        "CREATE INDEX holdout_looks_market ON holdout_looks(symbol, timeframe, cutoff)",
    ),
)
SCHEMA_VERSION = len(MIGRATIONS)


class DatabaseTooNewError(RuntimeError):
    pass


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def schema_version(self) -> int:
        return int(self.query("PRAGMA user_version")[0][0])

    def _migrate(self) -> None:
        current = self.schema_version()
        if current > SCHEMA_VERSION:
            raise DatabaseTooNewError(
                f"The database has schema version {current}, but this app supports up to "
                f"{SCHEMA_VERSION}. Use a newer app version or another data folder."
            )
        for number in range(current, SCHEMA_VERSION):
            with self.transaction() as conn:
                for statement in MIGRATIONS[number]:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {number + 1}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()
