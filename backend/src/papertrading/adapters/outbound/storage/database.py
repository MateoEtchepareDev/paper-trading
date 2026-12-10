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
    (
        """CREATE TABLE wallet_balances (
            wallet TEXT NOT NULL,
            asset TEXT NOT NULL,
            free TEXT NOT NULL,
            locked TEXT NOT NULL,
            PRIMARY KEY (wallet, asset)
        )""",
        """CREATE TABLE paper_orders (
            order_id INTEGER PRIMARY KEY,
            client_order_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL,
            type TEXT NOT NULL,
            time_in_force TEXT,
            orig_qty TEXT NOT NULL,
            orig_quote_order_qty TEXT,
            price TEXT,
            stop_price TEXT,
            trailing_delta INTEGER,
            status TEXT NOT NULL,
            executed_qty TEXT NOT NULL,
            cummulative_quote_qty TEXT NOT NULL,
            time INTEGER NOT NULL,
            update_time INTEGER NOT NULL,
            source TEXT NOT NULL,
            source_id TEXT,
            order_list_id INTEGER NOT NULL,
            lock_asset TEXT,
            lock_amount TEXT,
            leg_allot TEXT,
            triggered INTEGER NOT NULL DEFAULT 0
        )""",
        "CREATE INDEX paper_orders_symbol ON paper_orders(symbol, status)",
        """CREATE TABLE paper_order_lists (
            list_id INTEGER PRIMARY KEY,
            asset TEXT NOT NULL,
            amount TEXT NOT NULL
        )""",
        """CREATE TABLE paper_fills (
            trade_id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL,
            price TEXT NOT NULL,
            qty TEXT NOT NULL,
            quote_qty TEXT NOT NULL,
            commission TEXT NOT NULL,
            commission_asset TEXT NOT NULL,
            is_maker INTEGER NOT NULL,
            time INTEGER NOT NULL
        )""",
        "CREATE INDEX paper_fills_order ON paper_fills(order_id)",
        """CREATE TABLE ledger (
            entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
            time INTEGER NOT NULL,
            wallet TEXT NOT NULL,
            kind TEXT NOT NULL,
            asset TEXT NOT NULL,
            free_delta TEXT NOT NULL,
            locked_delta TEXT NOT NULL,
            order_id INTEGER,
            trade_id INTEGER,
            note TEXT
        )""",
        """CREATE TABLE account_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            time INTEGER NOT NULL,
            kind TEXT NOT NULL,
            detail TEXT NOT NULL
        )""",
        """CREATE TABLE trading_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )""",
    ),
    (
        """CREATE TABLE paper_trails (
            order_id INTEGER PRIMARY KEY,
            active INTEGER NOT NULL,
            extreme TEXT NOT NULL,
            ref TEXT NOT NULL
        )""",
        """CREATE TABLE paper_crossed (
            order_id INTEGER NOT NULL,
            price TEXT NOT NULL,
            qty TEXT NOT NULL,
            PRIMARY KEY (order_id, price)
        )""",
    ),
    (
        """CREATE TABLE live_runs (
            run_id TEXT PRIMARY KEY,
            created INTEGER NOT NULL,
            status TEXT NOT NULL,
            label TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            config TEXT NOT NULL,
            state TEXT NOT NULL
        )""",
        "CREATE INDEX live_runs_status ON live_runs(status, created)",
        """CREATE TABLE live_orders (
            run_id TEXT NOT NULL REFERENCES live_runs(run_id),
            order_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            PRIMARY KEY (run_id, order_id)
        )""",
        """CREATE TABLE live_fills (
            run_id TEXT NOT NULL REFERENCES live_runs(run_id),
            trade_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            PRIMARY KEY (run_id, trade_id)
        )""",
        """CREATE TABLE live_equity (
            run_id TEXT NOT NULL REFERENCES live_runs(run_id),
            time INTEGER NOT NULL,
            equity TEXT NOT NULL,
            PRIMARY KEY (run_id, time)
        )""",
        """CREATE TABLE live_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES live_runs(run_id),
            time INTEGER NOT NULL,
            kind TEXT NOT NULL,
            detail TEXT NOT NULL
        )""",
        "CREATE INDEX live_events_run ON live_events(run_id, event_id)",
    ),
    (
        """CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            time INTEGER NOT NULL,
            kind TEXT NOT NULL,
            severity TEXT NOT NULL,
            source TEXT NOT NULL,
            message TEXT NOT NULL,
            data TEXT NOT NULL
        )""",
        "CREATE INDEX events_kind ON events(kind, id)",
        """CREATE TABLE price_alerts (
            alert_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            condition TEXT NOT NULL,
            value TEXT NOT NULL,
            mode TEXT NOT NULL,
            cooldown_ms INTEGER NOT NULL,
            created INTEGER NOT NULL,
            last_fired INTEGER
        )""",
    ),
    (
        """CREATE TABLE agent_sessions (
            agent_id TEXT PRIMARY KEY,
            created INTEGER NOT NULL,
            status TEXT NOT NULL,
            config TEXT NOT NULL,
            state TEXT NOT NULL
        )""",
        "CREATE INDEX agent_sessions_status ON agent_sessions(status, created)",
        """CREATE TABLE agent_orders (
            agent_id TEXT NOT NULL REFERENCES agent_sessions(agent_id),
            order_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            PRIMARY KEY (agent_id, order_id)
        )""",
        """CREATE TABLE agent_fills (
            agent_id TEXT NOT NULL REFERENCES agent_sessions(agent_id),
            trade_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            PRIMARY KEY (agent_id, trade_id)
        )""",
        """CREATE TABLE agent_equity (
            agent_id TEXT NOT NULL REFERENCES agent_sessions(agent_id),
            time INTEGER NOT NULL,
            equity TEXT NOT NULL,
            PRIMARY KEY (agent_id, time)
        )""",
        """CREATE TABLE agent_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id TEXT NOT NULL REFERENCES agent_sessions(agent_id),
            time INTEGER NOT NULL,
            kind TEXT NOT NULL,
            detail TEXT NOT NULL
        )""",
        "CREATE INDEX agent_events_agent ON agent_events(agent_id, event_id)",
        """CREATE TABLE agent_decisions (
            decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id TEXT NOT NULL REFERENCES agent_sessions(agent_id),
            time INTEGER NOT NULL,
            trigger TEXT NOT NULL,
            action TEXT NOT NULL,
            reasoning TEXT NOT NULL,
            confidence TEXT,
            next_check TEXT,
            model TEXT,
            driver TEXT NOT NULL,
            orders_placed TEXT NOT NULL,
            orders_cancelled TEXT NOT NULL,
            refusals TEXT NOT NULL,
            tokens_in INTEGER,
            tokens_out INTEGER,
            latency_ms INTEGER,
            briefing_hash TEXT,
            briefing_text TEXT,
            outcome TEXT
        )""",
        "CREATE INDEX agent_decisions_agent ON agent_decisions(agent_id, decision_id)",
    ),
    (
        "ALTER TABLE agent_decisions ADD COLUMN model_calls INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE agent_decisions ADD COLUMN tool_calls TEXT",
    ),
    (
        "ALTER TABLE live_runs ADD COLUMN parent_agent_id TEXT",
        "CREATE INDEX live_runs_parent ON live_runs(parent_agent_id, created)",
        "ALTER TABLE agent_sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'trade'",
        "ALTER TABLE agent_decisions ADD COLUMN children TEXT NOT NULL DEFAULT '[]'",
    ),
    (
        "ALTER TABLE agent_decisions ADD COLUMN pnl TEXT",
        "ALTER TABLE agent_decisions ADD COLUMN move_1h TEXT",
        "ALTER TABLE agent_decisions ADD COLUMN move_4h TEXT",
        "ALTER TABLE agent_decisions ADD COLUMN direction INTEGER",
        "ALTER TABLE agent_decisions ADD COLUMN hit_1h INTEGER",
        "ALTER TABLE agent_decisions ADD COLUMN hit_4h INTEGER",
        "ALTER TABLE agent_decisions ADD COLUMN outcome_final INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE agent_decisions ADD COLUMN outcome_missing INTEGER NOT NULL DEFAULT 0",
        "CREATE INDEX agent_decisions_final ON agent_decisions(outcome_final, agent_id)",
    ),
    (
        """CREATE TABLE agent_tokens (
            token_hash TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES agent_sessions(agent_id),
            created INTEGER NOT NULL,
            revoked INTEGER
        )""",
        "CREATE INDEX agent_tokens_agent ON agent_tokens(agent_id)",
    ),
    (
        """CREATE TABLE sweeps (
            sweep_id TEXT PRIMARY KEY,
            strategy TEXT,
            strategy_version INTEGER,
            code_hash TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            period_start INTEGER NOT NULL,
            period_end INTEGER NOT NULL,
            settings TEXT NOT NULL,
            params TEXT NOT NULL,
            grid TEXT NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL,
            created INTEGER NOT NULL,
            finished INTEGER,
            error TEXT,
            run_ids TEXT NOT NULL
        )""",
        "CREATE INDEX sweeps_created ON sweeps(created)",
        "ALTER TABLE runs ADD COLUMN sweep_id TEXT",
        "CREATE INDEX runs_sweep ON runs(sweep_id)",
    ),
    ("ALTER TABLE runs ADD COLUMN bar_magnifier INTEGER NOT NULL DEFAULT 0",),
    (
        """CREATE TABLE fetched_ranges (
            venue TEXT NOT NULL,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            start_ms INTEGER NOT NULL,
            end_ms INTEGER NOT NULL,
            PRIMARY KEY (venue, symbol, timeframe, start_ms)
        )""",
    ),
    (
        """CREATE TABLE futures_journal (
            owner TEXT NOT NULL,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (owner, seq)
        )""",
    ),
    (
        """CREATE TABLE algo_orders (
            algo_id INTEGER PRIMARY KEY,
            market TEXT NOT NULL,
            status TEXT NOT NULL,
            body TEXT NOT NULL
        )""",
    ),
    (
        """CREATE TABLE replay_sessions (
            replay_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            period_start INTEGER NOT NULL,
            period_end INTEGER NOT NULL,
            initial_quote TEXT NOT NULL,
            bar_magnifier INTEGER NOT NULL,
            status TEXT NOT NULL,
            created INTEGER NOT NULL,
            stopped INTEGER,
            run_id TEXT,
            revealed INTEGER NOT NULL
        )""",
        """CREATE TABLE replay_events (
            replay_id TEXT NOT NULL REFERENCES replay_sessions(replay_id),
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (replay_id, seq)
        )""",
        "CREATE INDEX replay_sessions_status ON replay_sessions(status)",
    ),
    (
        """CREATE TABLE margin_journal (
            owner TEXT NOT NULL,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (owner, seq)
        )""",
    ),
    (
        """CREATE TABLE funding_arb_bots (
            bot_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            status TEXT NOT NULL,
            config TEXT NOT NULL,
            state TEXT NOT NULL,
            created INTEGER NOT NULL,
            updated INTEGER NOT NULL
        )""",
        "CREATE INDEX funding_arb_bots_status ON funding_arb_bots(status)",
    ),
)
SCHEMA_VERSION = len(MIGRATIONS)


class DatabaseTooNewError(RuntimeError):
    pass


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._depth = 0  # > 0 while a transaction is open; nested calls join it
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
        """One transaction. A call made inside an open one joins it: the outer block commits or
        rolls back everything, so two stores can share one unit of work."""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self._conn
                finally:
                    self._depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield self._conn
            except BaseException:
                self._depth = 0
                self._conn.execute("ROLLBACK")
                raise
            self._depth = 0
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
