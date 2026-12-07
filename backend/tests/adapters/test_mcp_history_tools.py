"""F11 MCP tools: save_strategy, run by strategy, list_runs, compare_runs, request, restart."""

import re
from pathlib import Path
from typing import Any

from application.fakes import FakeClock
from application.test_run_backtest import END, NOW, START, FakeSandbox, build_market
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.tools import BacktestTools
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.jobs import JobRunner
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy

CODE = "def on_candle(ctx):\n    pass\n"
RUN_ID = re.compile(r"r-[0-9a-f]{8}")


def build_server(db_path: Path, sandbox: FakeSandbox | None = None) -> FastMCP:
    market = build_market()
    fake = sandbox or FakeSandbox()
    clock = FakeClock(NOW).__call__
    db = Database(db_path)
    store = SqliteRunStore(db)
    registry = RunRegistry(store=store)
    tools = BacktestTools(
        GetGuide("guide", {}, market),
        market,
        ValidateStrategy(market, fake, clock),
        RunBacktest(market, fake, registry, clock),
        registry,
        JobRunner(),
        max_wait_s=600.0,
        strategies=StrategyService(SqliteStrategyStore(db), fake, market, clock),
    )
    return build_mcp_server(tools)


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def call(server: FastMCP, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async with create_connected_server_and_client_session(server) as client:
        return await client.call_tool(name, arguments)


def backtest_args(**extra: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": END}
    args.update(extra)
    return args


async def test_save_strategy_reports_saved_then_unchanged(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite")
    first = await call(server, "save_strategy", {"name": "momentum", "code": CODE})
    assert not first.isError
    assert text_of(first).startswith("saved momentum@1 (params:")
    again = await call(server, "save_strategy", {"name": "momentum", "code": CODE})
    assert text_of(again) == "unchanged: momentum@1 has the same code"


async def test_run_by_strategy_name_and_repeat_from_the_request(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite")
    await call(server, "save_strategy", {"name": "momentum", "code": CODE})
    ran = await call(server, "run_backtest", backtest_args(strategy="momentum"))
    assert not ran.isError
    run_id = (ran.structuredContent or {})["run_id"]
    assert (ran.structuredContent or {})["strategy"] == "momentum@1"

    request = await call(server, "get_run", {"run_id": run_id, "detail": "request"})
    assert "strategy: momentum@1" in text_of(request)
    assert "code:" not in text_of(request)
    shown = await call(
        server, "get_run", {"run_id": run_id, "detail": "request", "include_code": True}
    )
    assert "pass" in text_of(shown)

    repeat = await call(server, "run_backtest", backtest_args(strategy="momentum@1"))
    assert (repeat.structuredContent or {})["fingerprint"] == (
        (ran.structuredContent or {})["fingerprint"]
    )
    assert (repeat.structuredContent or {})["metrics"] == ((ran.structuredContent or {})["metrics"])


async def test_code_or_strategy_must_be_given_exactly_once(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite")
    neither = await call(server, "run_backtest", backtest_args())
    both = await call(server, "run_backtest", backtest_args(code=CODE, strategy="momentum"))
    unknown = await call(server, "run_backtest", backtest_args(strategy="nope"))
    assert neither.isError and text_of(neither).startswith("error invalid_request")
    assert both.isError and text_of(both).startswith("error invalid_request")
    assert unknown.isError and text_of(unknown).startswith("error strategy_not_found")


async def test_list_and_compare_show_the_runs(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite")
    await call(server, "save_strategy", {"name": "momentum", "code": CODE})
    first = await call(server, "run_backtest", backtest_args(strategy="momentum"))
    second = await call(server, "run_backtest", backtest_args(code=CODE, seed=3))
    ids = [(first.structuredContent or {})["run_id"], (second.structuredContent or {})["run_id"]]

    listed = await call(server, "list_runs", {"sort": "created", "limit": 20})
    text = text_of(listed)
    assert text.splitlines()[-1] == "runs 1-2 of 2"
    assert all(len(line) <= 120 for line in text.splitlines())
    assert "momentum@1" in text and "raw code" in text
    assert (listed.structuredContent or {})["total"] == 2

    only_strategy = await call(server, "list_runs", {"strategy": "momentum"})
    assert (only_strategy.structuredContent or {})["total"] == 1

    compared = await call(server, "compare_runs", {"run_ids": ids})
    assert not compared.isError
    lines = text_of(compared).splitlines()
    assert len(lines) <= 30 and len(text_of(compared)) <= 2500
    assert ids[0] in lines[0] and ids[1] in lines[0]
    assert any(line.startswith("differences:") and "settings" in line for line in lines)
    assert lines[-1].startswith("best by sharpe:")

    missing = await call(server, "compare_runs", {"run_ids": [ids[0], "r-00000000"]})
    assert missing.isError and text_of(missing).startswith("error run_not_found")
    single = await call(server, "compare_runs", {"run_ids": [ids[0]]})
    assert single.isError and text_of(single).startswith("error invalid_request")


async def test_runs_and_strategies_survive_a_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "db.sqlite"
    server = build_server(db_path)
    await call(server, "save_strategy", {"name": "momentum", "code": CODE})
    ran = await call(server, "run_backtest", backtest_args(strategy="momentum"))
    run_id = (ran.structuredContent or {})["run_id"]
    before = text_of(await call(server, "get_run", {"run_id": run_id, "detail": "trades"}))

    restarted = build_server(db_path)
    after = await call(restarted, "get_run", {"run_id": run_id, "detail": "trades"})
    assert text_of(after) == before
    metrics = await call(restarted, "get_run", {"run_id": run_id, "detail": "metrics"})
    assert (metrics.structuredContent or {})["metrics"] is not None
    resaved = await call(restarted, "save_strategy", {"name": "momentum", "code": CODE})
    assert text_of(resaved) == "unchanged: momentum@1 has the same code"
    assert RUN_ID.fullmatch(run_id)


async def test_app_start_marks_interrupted_runs_failed(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from papertrading.application.runs import BacktestRequest, RunRecord, RunStatus
    from papertrading.main import Services, create_app

    db_path = tmp_path / "db.sqlite"
    store = SqliteRunStore(Database(db_path))
    request = BacktestRequest(code=CODE, symbol="BTCUSDT", timeframe="1h", start=START, end=END)
    store.save(RunRecord("r-0000abcd", request, RunStatus.RUNNING, timings={"queued": 1}))

    market = build_market()
    fake = FakeSandbox()
    clock = FakeClock(NOW).__call__
    db = Database(db_path)
    registry = RunRegistry(store=SqliteRunStore(db))
    services = Services(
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
    with TestClient(create_app(services)):
        pass
    server = build_mcp_server(
        BacktestTools(
            services.guide,
            market,
            services.validate,
            services.backtests,
            RunRegistry(store=SqliteRunStore(Database(db_path))),
            JobRunner(),
            600.0,
            services.strategies,
        )
    )
    result = await call(server, "get_run", {"run_id": "r-0000abcd"})
    assert text_of(result).startswith("run r-0000abcd: failed")
    assert "error run_interrupted: The app stopped during the run. Hint: run it again" in (
        text_of(result)
    )
