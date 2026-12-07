"""F11 SQLite stores: migrations, restart round trip (AC1), interrupted runs, search (AC5)."""

import sqlite3
import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from application.fakes import FakeClock
from application.test_run_backtest import END, NOW, START, FakeSandbox, build_market

from papertrading.adapters.outbound.storage.database import (
    SCHEMA_VERSION,
    Database,
    DatabaseTooNewError,
)
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.ports import RunQuery
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import (
    BacktestRequest,
    RunRecord,
    RunRegistry,
    RunStatus,
)
from papertrading.application.strategies import StrategyService
from papertrading.domain.metrics.report import Metrics


def tables(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    finally:
        conn.close()
    return {str(row[0]) for row in rows}


def request(**changes: object) -> BacktestRequest:
    base = BacktestRequest(code="x = 1\n", symbol="BTCUSDT", timeframe="1h", start=START, end=END)
    return replace(base, **changes)  # type: ignore[arg-type]


async def real_run(db_path: Path, code: str = "x = 1\n") -> tuple[RunRecord, SqliteRunStore]:
    db = Database(db_path)
    store = SqliteRunStore(db)
    market = build_market()
    clock = FakeClock(NOW).__call__
    registry = RunRegistry(store=store)
    backtests = RunBacktest(market, FakeSandbox(), registry, clock)
    record = await backtests.execute(request(code=code, params={"fast": 5, "ratio": 0.5}))
    return record, store


def test_new_database_is_at_latest_version_and_reopening_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "papertrading.db"
    db = Database(path)
    assert db.schema_version() == SCHEMA_VERSION
    before = tables(path)
    db.close()
    reopened = Database(path)
    assert reopened.schema_version() == SCHEMA_VERSION
    reopened.close()
    assert tables(path) == before
    assert {"runs", "run_details", "code", "strategies"} <= before


def test_newer_database_gives_a_clear_error(tmp_path: Path) -> None:
    path = tmp_path / "papertrading.db"
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(DatabaseTooNewError, match="supports up to"):
        Database(path)


async def test_run_survives_a_restart_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "papertrading.db"
    record, _ = await real_run(path)
    assert record.status is RunStatus.DONE
    assert record.metrics is not None and record.round_trips is not None

    restarted = SqliteRunStore(Database(path))
    loaded = restarted.get(record.run_id)
    assert loaded == record
    assert loaded is not None and loaded.metrics == record.metrics


def test_missing_run_is_none(tmp_path: Path) -> None:
    assert SqliteRunStore(Database(tmp_path / "db.sqlite")).get("r-00000000") is None


async def test_identical_code_is_stored_once(tmp_path: Path) -> None:
    path = tmp_path / "papertrading.db"
    await real_run(path)
    _, store = await real_run(path)
    assert store is not None
    conn = sqlite3.connect(path)
    count = conn.execute("SELECT COUNT(*) FROM code").fetchone()[0]
    conn.close()
    assert count == 1


async def test_strategy_versions_round_trip_and_code_is_shared(tmp_path: Path) -> None:
    db = Database(tmp_path / "papertrading.db")
    store = SqliteStrategyStore(db)
    market = build_market()
    clock = FakeClock(NOW).__call__
    service = StrategyService(store, FakeSandbox(), market, clock)
    first = await service.save("momentum", "a = 1\n", "first")
    again = await service.save("momentum", "a = 1\n")
    second = await service.save("momentum", "a = 2\n")
    assert (first.version, again.version, second.version) == (1, 1, 2)
    assert store.get("momentum", None) == store.get("momentum", 2)
    assert store.get("momentum", 1) is not None
    summary = store.list()
    assert [(s.name, s.latest, s.versions) for s in summary] == [("momentum", 2, 2)]


async def test_interrupted_runs_are_marked_failed(tmp_path: Path) -> None:
    db = Database(tmp_path / "papertrading.db")
    store = SqliteRunStore(db)
    stuck = RunRecord("r-00000001", request(), status=RunStatus.RUNNING, timings={"queued": 1})
    done = RunRecord("r-00000002", request(), status=RunStatus.DONE, timings={"queued": 2})
    store.save(stuck)
    store.save(done)
    assert store.mark_interrupted() == 1
    failed = store.get("r-00000001")
    assert failed is not None and failed.status is RunStatus.FAILED
    assert failed.error is not None and failed.error.code == "run_interrupted"
    untouched = store.get("r-00000002")
    assert untouched is not None and untouched.status is RunStatus.DONE


def _record(i: int, template: Metrics, sharpe: float | None, symbol: str = "BTCUSDT") -> RunRecord:
    metrics = None
    if sharpe is not None:
        trades = replace(template.trades_all, trades=i % 40)
        metrics = replace(template, sharpe=sharpe, trades_all=trades, total_return_pct=float(i))
    return RunRecord(
        run_id=f"r-{i:08x}",
        request=request(symbol=symbol, seed=i),
        status=RunStatus.DONE,
        timings={"queued": 1_000 + i},
        metrics=metrics,
    )


async def test_search_filters_sorts_nulls_last_and_pages(tmp_path: Path) -> None:
    path = tmp_path / "papertrading.db"
    seeded, _ = await real_run(path)
    assert seeded.metrics is not None
    store = SqliteRunStore(Database(path))
    for i in range(12):
        store.save(_record(i, seeded.metrics, None if i % 4 == 0 else float(i) / 10))
    store.save(_record(99, seeded.metrics, 0.5, symbol="ETHUSDT"))

    rows, total = store.search(RunQuery(sort="sharpe", limit=100))
    assert total == 14
    scored = [row.sharpe for row in rows if row.sharpe is not None]
    assert scored == sorted(scored, reverse=True)
    assert all(row.sharpe is None for row in rows[len(scored) :])

    page, _ = store.search(RunQuery(sort="sharpe", limit=3, offset=3))
    assert [row.run_id for row in page] == [row.run_id for row in rows[3:6]]

    eth, eth_total = store.search(RunQuery(symbol="ETHUSDT"))
    assert eth_total == 1 and eth[0].run_id == f"r-{99:08x}"

    trips, trip_total = store.search(RunQuery(min_round_trips=10, sort="round_trips"))
    assert trip_total >= 1 and all(
        row.round_trips is not None and row.round_trips >= 10 for row in trips
    )

    done, _ = store.search(RunQuery(status="failed"))
    assert done == []


async def test_list_of_500_stored_runs_is_fast(tmp_path: Path) -> None:
    path = tmp_path / "papertrading.db"
    seeded, _ = await real_run(path)
    assert seeded.metrics is not None
    store = SqliteRunStore(Database(path))
    for i in range(500):
        store.save(_record(i, seeded.metrics, float(i % 97) / 10))
    started = time.perf_counter()
    rows, total = store.search(RunQuery(sort="sharpe", limit=20))
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert total == 501 and len(rows) == 20
    assert elapsed_ms < 200, f"list took {elapsed_ms:.1f} ms"


def test_decimal_fields_are_strings_in_the_details(tmp_path: Path) -> None:
    from papertrading.adapters.outbound.storage.run_codec import decode_details, encode_details
    from papertrading.domain.models import Fill, Side

    fill = Fill(
        1,
        1,
        "BTCUSDT",
        Side.BUY,
        Decimal("0.1"),
        Decimal("0.5"),
        Decimal("0.05"),
        Decimal("0.00001"),
        "BTC",
        False,
        1_700_000_000_000,
    )
    record = RunRecord("r-00000003", request(), status=RunStatus.DONE, fills=[fill])
    details = decode_details(encode_details(record))
    assert details["fills"][0]["price"] == "0.1"
    assert details["fills"][0]["commission"] == "0.00001"
