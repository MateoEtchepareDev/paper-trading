"""F11 tester: run history through the MCP tools on a real SQLite file (fake market and sandbox)."""

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

from application.fakes import FakeClock
from application.test_run_backtest import END, HOUR, NOW, START, FakeSandbox, build_market
from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.jobs import JobRunner
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRecord, RunRegistry, RunStatus
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.main import Services, build_tools, create_app

CODE = "def on_candle(ctx):\n    pass\n"
CODE2 = "def on_candle(ctx):\n    return []\n"
CODE3 = "def on_candle(ctx):\n    ctx.noop()\n"
SORT_FIELDS = {
    "created": "created",
    "total_return": "total_return_pct",
    "sharpe": "sharpe",
    "sortino": "sortino",
    "calmar": "calmar",
    "max_drawdown": "max_drawdown_pct",
    "profit_factor": "profit_factor",
    "win_rate": "win_rate_pct",
    "round_trips": "round_trips",
}


def make_services(db_path: Path, sandbox: FakeSandbox | None = None) -> Services:
    market = build_market()
    fake = sandbox or FakeSandbox()
    clock = FakeClock(NOW).__call__
    db = Database(db_path)
    registry = RunRegistry(store=SqliteRunStore(db))
    return Services(
        market=market,
        sandbox=fake,
        registry=registry,
        jobs=JobRunner(),
        guide=GetGuide("guide", {}, market),
        validate=ValidateStrategy(market, fake, clock),
        backtests=RunBacktest(market, fake, registry, clock),
        strategies=StrategyService(SqliteStrategyStore(db), fake, market, clock),
        max_wait_s=600.0,
    )


def server_for(services: Services) -> FastMCP:
    return build_mcp_server(build_tools(services))


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


def sc(result: CallToolResult) -> dict[str, Any]:
    return result.structuredContent or {}


async def call(server: FastMCP, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async with create_connected_server_and_client_session(server) as client:
        return await client.call_tool(name, arguments)


def bt(**extra: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": END}
    args.update(extra)
    return args


def interrupted_record(run_id: str) -> RunRecord:
    request = BacktestRequest(code=CODE, symbol="BTCUSDT", timeframe="1h", start=START, end=END)
    return RunRecord(run_id, request, RunStatus.RUNNING, timings={"queued": 1})


# Check 1
async def test_check1_restart_keeps_runs_identical(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    first = make_services(db)
    ids: list[str] = []
    with TestClient(create_app(first)):
        srv = server_for(first)
        await call(srv, "save_strategy", {"name": "momentum", "code": CODE})
        for quote in (10000.0, 5000.0, 2000.0):
            ran = await call(srv, "run_backtest", bt(strategy="momentum", initial_quote=quote))
            assert not ran.isError, text_of(ran)
            ids.append(sc(ran)["run_id"])
        before = {
            (i, d): text_of(await call(srv, "get_run", {"run_id": i, "detail": d}))
            for i in ids
            for d in ("summary", "metrics", "trades", "logs")
        }
        before_list = text_of(await call(srv, "list_runs", {}))

    second = make_services(db)
    with TestClient(create_app(second)):
        srv2 = server_for(second)
        listed = await call(srv2, "list_runs", {})
        assert text_of(listed) == before_list
        assert text_of(listed).splitlines()[-1] == "runs 1-3 of 3"
        assert {row["run_id"] for row in sc(listed)["runs"]} == set(ids)
        for (i, d), text in before.items():
            after = text_of(await call(srv2, "get_run", {"run_id": i, "detail": d}))
            assert after == text, f"{i} {d} changed after restart"


# Check 2
async def test_check2_interrupted_run_fails_and_lists_fine(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    seeded = make_services(db)
    with TestClient(create_app(seeded)):
        done = sc(await call(server_for(seeded), "run_backtest", bt(code=CODE)))["run_id"]
    SqliteRunStore(Database(db)).save(interrupted_record("r-0000abcd"))

    restarted = make_services(db)
    with TestClient(create_app(restarted)):
        srv = server_for(restarted)
        got = text_of(await call(srv, "get_run", {"run_id": "r-0000abcd"}))
        assert got.startswith("run r-0000abcd: failed"), got
        assert "run_interrupted" in got and "Hint: run it again with run_backtest" in got, got
        listed = text_of(await call(srv, "list_runs", {}))
        assert "r-0000abcd failed" in listed, listed
        assert listed.splitlines()[-1] == "runs 1-2 of 2", listed
        only_failed = await call(srv, "list_runs", {"status": "failed"})
        assert sc(only_failed)["total"] == 1
        compared = await call(srv, "compare_runs", {"run_ids": [done, "r-0000abcd"]})
        assert not compared.isError, text_of(compared)
        assert len(text_of(compared).splitlines()) <= 30


# Check 3
async def test_check3_save_strategy_and_name_rules(tmp_path: Path) -> None:
    fake = FakeSandbox()
    srv = server_for(make_services(tmp_path / "db.sqlite", fake))
    first = text_of(await call(srv, "save_strategy", {"name": "momentum", "code": CODE}))
    assert first.startswith("saved momentum@1 (params:") and "warm-up" in first, first
    same = text_of(await call(srv, "save_strategy", {"name": "momentum", "code": CODE}))
    assert same == "unchanged: momentum@1 has the same code", same
    changed = await call(srv, "save_strategy", {"name": "momentum", "code": CODE2})
    assert text_of(changed).startswith("saved momentum@2 (params:"), text_of(changed)
    again = text_of(await call(srv, "save_strategy", {"name": "momentum", "code": CODE2}))
    assert again == "unchanged: momentum@2 has the same code", again

    fake._load_error = DomainError(
        ErrorInfo(
            code="strategy_syntax",
            message="invalid syntax",
            hint="fix the code at this line",
            location="strategy",
            details={"line": "2"},
        )
    )
    broken = await call(srv, "save_strategy", {"name": "momentum", "code": "def on_candle(:"})
    assert broken.isError, text_of(broken)
    assert "(line 2)" in text_of(broken) and "fix the code at this line" in text_of(broken)
    fake._load_error = None
    after_broken = text_of(await call(srv, "save_strategy", {"name": "momentum", "code": CODE3}))
    assert after_broken.startswith("saved momentum@3 "), after_broken

    for bad in ("", "a b", "x" * 65, "../x"):
        res = await call(srv, "save_strategy", {"name": bad, "code": CODE})
        assert res.isError and text_of(res).startswith("error invalid_request"), (bad, text_of(res))

    latest = await call(srv, "run_backtest", bt(strategy="momentum"))
    assert sc(latest)["strategy"] == "momentum@3", text_of(latest)
    v1 = await call(srv, "run_backtest", bt(strategy="momentum@1"))
    assert sc(v1)["strategy"] == "momentum@1", text_of(v1)
    missing_v = await call(srv, "run_backtest", bt(strategy="momentum@99"))
    assert missing_v.isError, text_of(missing_v)
    unknown = await call(srv, "run_backtest", bt(strategy="nope"))
    assert unknown.isError, text_of(unknown)
    both = await call(srv, "run_backtest", bt(code=CODE, strategy="momentum"))
    neither = await call(srv, "run_backtest", bt())
    assert both.isError and text_of(both).startswith("error invalid_request"), text_of(both)
    assert neither.isError and text_of(neither).startswith("error invalid_request"), text_of(
        neither
    )


# Check 4
async def test_check4_repeat_from_request_gives_same_fingerprint(tmp_path: Path) -> None:
    services = make_services(tmp_path / "db.sqlite")
    srv = server_for(services)
    await call(srv, "save_strategy", {"name": "momentum", "code": CODE2})
    raw = await call(srv, "run_backtest", bt(code=CODE, params={"fast": 3}, seed=7))
    via_name = await call(srv, "run_backtest", bt(strategy="momentum@1"))
    for original in (raw, via_name):
        run_id = sc(original)["run_id"]
        request = await call(
            srv, "get_run", {"run_id": run_id, "detail": "request", "include_code": True}
        )
        req = sc(request)
        assert req["code"] in (CODE, CODE2), text_of(request)
        repeat = await call(
            srv,
            "run_backtest",
            {
                "symbol": req["symbol"],
                "timeframe": req["timeframe"],
                "start": req["start"],
                "end": req["end"],
                "code": req["code"],
                "params": req["params"],
                "initial_quote": float(req["initial_quote"]),
                "seed": req["seed"],
            },
        )
        assert not repeat.isError, text_of(repeat)
        assert sc(repeat)["fingerprint"] == sc(original)["fingerprint"]
        assert sc(repeat)["metrics"] == sc(original)["metrics"]


# Check 5 and 6 share a fixture of stored runs
async def _seed_runs(tmp_path: Path, count: int) -> tuple[Path, list[str], str]:
    db = tmp_path / "db.sqlite"
    services = make_services(db)
    srv = server_for(services)
    await call(srv, "save_strategy", {"name": "m" * 64, "code": CODE2})
    ids: list[str] = []
    for i in range(count):
        end = END - (i + 1) * 2 * HOUR
        extra: dict[str, Any] = {"code": CODE} if i % 2 else {"strategy": "m" * 64}
        ran = await call(srv, "run_backtest", bt(end=end, **extra))
        assert not ran.isError, text_of(ran)
        ids.append(sc(ran)["run_id"])
    SqliteRunStore(Database(db)).save(interrupted_record("r-0000abcd"))
    return db, ids, "r-0000abcd"


async def test_check5_list_runs_sorts_filters_and_pages(tmp_path: Path) -> None:
    db, _, failed_id = await _seed_runs(tmp_path, 3)
    with TestClient(create_app(make_services(db))):
        srv = server_for(make_services(db))
        for key, field in SORT_FIELDS.items():
            for desc in (True, False):
                res = await call(srv, "list_runs", {"sort": key, "descending": desc, "limit": 100})
                rows = sc(res)["runs"]
                values = [row[field] for row in rows]
                present = [v for v in values if v is not None]
                assert present == sorted(present, reverse=desc), (key, desc, values)
                nulls_at = [i for i, v in enumerate(values) if v is None]
                assert nulls_at == list(range(len(values) - len(nulls_at), len(values))), (
                    key,
                    desc,
                    values,
                )
        failed_rows = [r for r in sc(await call(srv, "list_runs", {"limit": 100}))["runs"]]
        assert failed_rows[-1]["run_id"] == failed_id, "failed run with no metrics is not last"

        trips = await call(srv, "list_runs", {"min_round_trips": 1000000})
        assert text_of(trips) == "no runs match", text_of(trips)
        for bad in (0, 101):
            res = await call(srv, "list_runs", {"limit": bad})
            assert res.isError and text_of(res).startswith("error invalid_request"), text_of(res)

        page = await call(srv, "list_runs", {"limit": 2, "offset": 0})
        assert text_of(page).splitlines()[-1] == "runs 1-2 of 4; use offset=2 for more"
        last = await call(srv, "list_runs", {"limit": 2, "offset": 2})
        assert text_of(last).splitlines()[-1] == "runs 3-4 of 4"
        past = await call(srv, "list_runs", {"limit": 2, "offset": 50})
        assert text_of(past).splitlines()[-1] == "no runs at offset 50; 4 match", text_of(past)

        full = await call(srv, "list_runs", {"limit": 100})
        assert all(len(line) <= 120 for line in text_of(full).splitlines())
        assert all(len(line) <= 120 for line in text_of(past).splitlines())
        assert all(len(line) <= 120 for line in text_of(page).splitlines())
        with_trips = await call(srv, "list_runs", {"min_round_trips": 0, "limit": 100})
        assert sc(with_trips)["total"] >= 1


# Check 6
async def test_check6_compare_runs_limits_and_errors(tmp_path: Path) -> None:
    db, ids, failed_id = await _seed_runs(tmp_path, 9)
    services = make_services(db)
    with TestClient(create_app(services)):
        srv = server_for(services)
        pair = await call(srv, "compare_runs", {"run_ids": [ids[0], ids[1]]})
        assert not pair.isError, text_of(pair)
        assert len(text_of(pair).splitlines()) <= 30
        assert len(text_of(pair)) <= 2500

        ten = await call(srv, "compare_runs", {"run_ids": [*ids[:9], failed_id]})
        assert not ten.isError, text_of(ten)
        assert len(text_of(ten).splitlines()) <= 30, text_of(ten)
        assert len(text_of(ten)) <= 2500, len(text_of(ten))
        assert failed_id in text_of(ten)

        dup = await call(srv, "compare_runs", {"run_ids": [ids[0], ids[0]]})
        assert dup.isError or len(text_of(dup).splitlines()) <= 30, text_of(dup)

        missing = await call(srv, "compare_runs", {"run_ids": [ids[0], "r-00000000"]})
        assert missing.isError and text_of(missing).startswith("error run_not_found"), text_of(
            missing
        )
        one = await call(srv, "compare_runs", {"run_ids": [ids[0]]})
        assert one.isError and text_of(one).startswith("error invalid_request"), text_of(one)
        eleven_ids = [*ids, failed_id, ids[0]]
        eleven = await call(srv, "compare_runs", {"run_ids": eleven_ids})
        assert eleven.isError and text_of(eleven).startswith("error invalid_request"), text_of(
            eleven
        )


# Check 7
async def test_check7_concurrent_finishes_keep_db_intact(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    services = make_services(db, FakeSandbox(delay_s=0.05))
    srv = server_for(services)
    await call(srv, "save_strategy", {"name": "momentum", "code": CODE})
    first, second = await asyncio.gather(
        call(srv, "run_backtest", bt(strategy="momentum", seed=1)),
        call(srv, "run_backtest", bt(strategy="momentum", seed=2)),
    )
    assert not first.isError and not second.isError
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    listed = await call(srv, "list_runs", {})
    assert sc(listed)["total"] == 2, text_of(listed)
    got = {row["run_id"] for row in sc(listed)["runs"]}
    assert got == {sc(first)["run_id"], sc(second)["run_id"]}
