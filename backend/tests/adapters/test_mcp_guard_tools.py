"""F12 MCP tools: validate_on_holdout, the holdout line in get_guide, the significance summary
(AC6 limits), compare_runs and list_runs. No tool changes the share or resets the attempts."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from application.fakes import FakeClock
from application.test_run_backtest import END, HOUR, NOW, START, T0, FakeSandbox, build_market
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.formatters import backtest_summary
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.tools import BacktestTools
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRecord, RunRegistry, RunStatus
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.domain.metrics.report import MetricsInput, compute_metrics
from papertrading.domain.models import Candle

CODE = "def on_candle(ctx):\n    pass\n"
RUN_ID = re.compile(r"r-[0-9a-f]{8}")
FROZEN = T0 + 559 * HOUR  # 20% of the 699-hour stored span, rounded down to the hour


def build_server(db_path: Path, holdout_pct: float) -> FastMCP:
    market = build_market()
    fake = FakeSandbox()
    clock = FakeClock(NOW).__call__
    db = Database(db_path)
    registry = RunRegistry(store=SqliteRunStore(db))
    guard = GuardService(SqliteGuardStore(db), market, clock, initial_holdout_pct=holdout_pct)
    tools = BacktestTools(
        GetGuide("guide", {}, market, guard),
        market,
        ValidateStrategy(market, fake, clock, guard),
        RunBacktest(market, fake, registry, clock, guard),
        registry,
        JobRunner(),
        max_wait_s=600.0,
        strategies=StrategyService(SqliteStrategyStore(db), fake, market, clock),
        guard=guard,
    )
    return build_mcp_server(tools)


async def _download(server: FastMCP) -> None:
    await call(
        server, "download_data", {"symbol": "BTCUSDT", "timeframe": "1h", "start": T0, "end": NOW}
    )


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def call(server: FastMCP, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async with create_connected_server_and_client_session(server) as client:
        return await client.call_tool(name, arguments)


def backtest_args(**extra: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": END}
    args.update(extra)
    return args


def day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d")


async def test_the_person_only_tools_are_not_exposed(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite", holdout_pct=20.0)
    async with create_connected_server_and_client_session(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
    assert "validate_on_holdout" in names
    assert not {n for n in names if "holdout_pct" in n or "reset" in n or "epoch" in n}


async def test_get_guide_shows_holdout_off_or_the_frozen_cutoff(tmp_path: Path) -> None:
    off = build_server(tmp_path / "off.sqlite", holdout_pct=0.0)
    assert "holdout: off" in text_of(await call(off, "get_guide", {}))

    server = build_server(tmp_path / "on.sqlite", holdout_pct=20.0)
    await _download(server)
    assert "the cutoff is set at first use" in text_of(await call(server, "get_guide", {}))
    ran = await call(server, "run_backtest", backtest_args(code=CODE))
    assert not ran.isError
    guide = text_of(await call(server, "get_guide", {}))
    assert f"holdout: 20%, data from {day(FROZEN)} on is hidden for BTCUSDT 1h" in guide


async def test_backtest_summary_carries_the_significance_line(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite", holdout_pct=0.0)
    result = await call(server, "run_backtest", backtest_args(code=CODE))
    assert not result.isError
    text = text_of(result)
    assert len(text.splitlines()) <= 15
    assert re.search(r"deflated Sharpe (n/a|\d+%) \(1 attempt\); t ", text)
    assert "95% interval" in text
    assert "unseen data" in text


async def test_the_holdout_end_clip_is_reported_in_the_summary(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite", holdout_pct=20.0)
    await _download(server)
    result = await call(server, "run_backtest", backtest_args(code=CODE))
    assert not result.isError
    structured = result.structuredContent or {}
    assert any("end clipped to" in w for w in structured["warnings"])
    assert "bars (end shortened by the holdout)" in text_of(result)
    assert structured["metrics"] is not None


async def test_validate_on_holdout_shows_both_periods_and_counts_looks(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite", holdout_pct=20.0)
    await _download(server)
    ran = await call(server, "run_backtest", backtest_args(code=CODE))
    run_id = (ran.structuredContent or {})["run_id"]

    first = await call(server, "validate_on_holdout", {"run_id": run_id})
    assert not first.isError, text_of(first)
    text = text_of(first)
    assert text.startswith(f"holdout {run_id} on BTCUSDT 1h: {day(FROZEN)}")
    assert "in-sample" in text and "holdout" in text and "total return" in text
    assert "look 1 on this holdout" in text
    assert len(text.splitlines()) <= 15
    assert (first.structuredContent or {})["looks"] == 1

    second = await call(server, "validate_on_holdout", {"run_id": run_id})
    assert "has been used 2 times; each look makes it less trustworthy" in text_of(second)


async def test_validate_on_holdout_with_the_holdout_off_says_so(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite", holdout_pct=0.0)
    ran = await call(server, "run_backtest", backtest_args(code=CODE))
    run_id = (ran.structuredContent or {})["run_id"]
    result = await call(server, "validate_on_holdout", {"run_id": run_id})
    assert result.isError
    assert text_of(result).startswith("error holdout_off")
    assert "app settings" in text_of(result)


async def test_compare_and_list_show_the_guard_columns(tmp_path: Path) -> None:
    server = build_server(tmp_path / "db.sqlite", holdout_pct=0.0)
    first = await call(server, "run_backtest", backtest_args(code=CODE))
    second = await call(server, "run_backtest", backtest_args(code=CODE, params={"fast": 4}))
    ids = [(first.structuredContent or {})["run_id"], (second.structuredContent or {})["run_id"]]
    compared = text_of(await call(server, "compare_runs", {"run_ids": ids}))
    assert "deflated Sharpe" in compared and "attempts" in compared
    listed = await call(server, "list_runs", {"sort": "deflated_sharpe"})
    assert not listed.isError
    assert (listed.structuredContent or {})["total"] == 2


def _noisy_record() -> RunRecord:
    candles = [
        Candle(t=T0 + i * HOUR, o=100.0, h=101.0, l=99.0, c=100.0 + i % 3, v=1.0) for i in range(40)
    ]
    metrics = compute_metrics(
        MetricsInput(
            equity=[(c.t, 10_000.0 + 3.0 * (i % 5)) for i, c in enumerate(candles)],
            candles=candles,
            fills=[],
            initial_equity=10_000.0,
            periods_per_year=24 * 365,
        )
    )
    request = BacktestRequest(
        code=CODE, symbol="BTCUSDT", timeframe="1h", start=T0, end=T0 + 40 * HOUR
    )
    record = RunRecord(
        run_id="r-0000beef",
        request=request,
        status=RunStatus.DONE,
        quote_asset="USDT",
        bars=40,
        metrics=metrics,
        warnings=["w" * 160 for _ in range(12)] + ["x" * 200],
        timings={"queued": T0},
    )
    return record


def test_summary_with_every_warning_stays_within_15_lines_and_1500_chars() -> None:
    text = backtest_summary(_noisy_record())
    assert len(text.splitlines()) <= 15
    assert len(text) <= 1500
    assert "warnings:" in text
