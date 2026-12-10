"""F12 AC7: a database with the F11 schema keeps its runs; the SQLite guard store round trip."""

import json
import sqlite3
import zlib
from dataclasses import asdict
from pathlib import Path

from papertrading.adapters.outbound.storage.database import MIGRATIONS, SCHEMA_VERSION, Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.run_codec import run_columns
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.application.guard import attempt_key
from papertrading.application.ports import AttemptKey, RunQuery
from papertrading.application.runs import BacktestRequest, RunRecord, RunStatus, code_hash
from papertrading.domain.metrics.report import MetricsInput, compute_metrics
from papertrading.domain.models import Candle

HOUR = 3_600_000
T0 = 1_700_000_000_000 // HOUR * HOUR
F12_METRIC_FIELDS = (
    "sharpe_per_period",
    "skew",
    "kurtosis",
    "psr",
    "t_stat",
    "return_ci_low_pct",
    "return_ci_high_pct",
    "deflated_sharpe",
    "attempts",
)
CODE = "x = 1\n"


def _f11_database(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    for statement in MIGRATIONS[0]:
        conn.execute(statement)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    return conn


def _f11_run(conn: sqlite3.Connection) -> tuple[str, float]:
    """Insert a run the way F11 wrote it: summary columns it had, and metrics without F12 keys."""
    candles = [
        Candle(t=T0 + i * HOUR, o=100.0, h=101.0, l=99.0, c=100.0 + i, v=1.0) for i in range(12)
    ]
    metrics = compute_metrics(
        MetricsInput(
            equity=[(c.t, 10_000.0 + 10.0 * i) for i, c in enumerate(candles)],
            candles=candles,
            fills=[],
            initial_equity=10_000.0,
            periods_per_year=24 * 365,
        )
    )
    request = BacktestRequest(
        code=CODE,
        symbol="BTCUSDT",
        timeframe="1h",
        start=T0,
        end=T0 + 12 * HOUR,
        strategy="old",
        strategy_version=1,
    )
    record = RunRecord(
        run_id="r-0000f11a",
        request=request,
        status=RunStatus.DONE,
        quote_asset="USDT",
        bars=12,
        metrics=metrics,
        warnings=["only 0 round trip(s); fewer than 30 is weak evidence"],
        timings={"queued": T0},
    )
    columns = _columns_from_run(record)
    f11_names = [row[1] for row in conn.execute("PRAGMA table_info(runs)")]
    kept = {name: columns[name] for name in f11_names}
    conn.execute("INSERT OR IGNORE INTO code (hash, body) VALUES (?, ?)", (code_hash(CODE), CODE))
    conn.execute(
        f"INSERT INTO runs ({', '.join(kept)}) VALUES ({', '.join('?' for _ in kept)})",
        list(kept.values()),
    )
    old_metrics = {k: v for k, v in asdict(metrics).items() if k not in F12_METRIC_FIELDS}
    payload = {
        "metrics": old_metrics,
        "round_trips": [],
        "equity_curve": [],
        "orders": [],
        "fills": [],
        "rejected": [],
        "logs": [],
    }
    conn.execute(
        "INSERT INTO run_details (run_id, body) VALUES (?, ?)",
        (record.run_id, zlib.compress(json.dumps(payload, default=str).encode("utf-8"))),
    )
    conn.commit()
    return record.run_id, metrics.sharpe or 0.0


def _columns_from_run(record: RunRecord) -> dict[str, object]:

    return dict(run_columns(record))


def test_an_f11_database_opens_and_its_run_reads_back(tmp_path: Path) -> None:
    path = tmp_path / "papertrading.db"
    conn = _f11_database(path)
    run_id, sharpe = _f11_run(conn)
    conn.close()

    db = Database(path)
    assert db.schema_version() == SCHEMA_VERSION == 19
    store = SqliteRunStore(db)
    record = store.get(run_id)
    assert record is not None
    assert record.status is RunStatus.DONE
    assert record.kind == "backtest"
    assert record.source_run_id is None
    assert record.warnings == ["only 0 round trip(s); fewer than 30 is weak evidence"]
    assert record.metrics is not None
    assert record.metrics.sharpe == sharpe
    assert record.metrics.attempts is None
    assert record.metrics.deflated_sharpe is None
    assert record.metrics.t_stat is None
    rows, total = store.search(RunQuery())
    assert total == 1 and rows[0].run_id == run_id and rows[0].deflated_sharpe is None
    db.close()


def test_reopening_an_upgraded_database_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "papertrading.db"
    conn = _f11_database(path)
    run_id, _ = _f11_run(conn)
    conn.close()
    Database(path).close()
    reopened = Database(path)
    assert reopened.schema_version() == 19
    assert SqliteRunStore(reopened).get(run_id) is not None
    reopened.close()


def test_guard_store_keeps_attempts_per_epoch_and_one_row_per_key(tmp_path: Path) -> None:
    db = Database(tmp_path / "papertrading.db")
    store = SqliteGuardStore(db)
    key = attempt_key(
        BacktestRequest(code=CODE, symbol="BTCUSDT", timeframe="1h", start=T0, end=T0 + HOUR)
    )
    for run_id in ("r-1", "r-2"):
        store.add_attempt(1, key, "BTCUSDT", "1h", T0, T0 + 10 * HOUR, 0.1, run_id, 1)
    store.add_attempt(2, key, "BTCUSDT", "1h", T0, T0 + 10 * HOUR, 0.1, "r-3", 1)
    assert len(store.attempts_overlapping(1, "BTCUSDT", "1h", T0, T0 + 5 * HOUR)) == 1
    assert len(store.attempts_overlapping(2, "BTCUSDT", "1h", T0, T0 + 5 * HOUR)) == 1
    assert store.attempts_overlapping(1, "BTCUSDT", "1h", T0 + 10 * HOUR, T0 + 20 * HOUR) == []
    assert store.attempts_overlapping(1, "ETHUSDT", "1h", T0, T0 + 5 * HOUR) == []
    db.close()


def test_guard_store_settings_cutoffs_and_looks(tmp_path: Path) -> None:
    db = Database(tmp_path / "papertrading.db")
    store = SqliteGuardStore(db)
    assert store.get_setting("holdout_pct") is None
    store.set_setting("holdout_pct", "20.0")
    assert store.get_setting("holdout_pct") == "20.0"
    store.cutoff_put("BTCUSDT", "1h", T0, 1)
    store.cutoff_put("BTCUSDT", "1h", T0 + HOUR, 2)
    assert store.cutoff_get("BTCUSDT", "1h") == T0
    key = AttemptKey("h", "{}", "[]")
    store.look_add("BTCUSDT", "1h", T0, key, "r-1", "r-2", 3)
    assert [look.run_id for look in store.looks("BTCUSDT", "1h", T0)] == ["r-1"]
    store.cutoffs_clear()
    assert store.cutoffs() == []
    db.close()
