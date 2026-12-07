"""F10 tester checks: MCP error paths, limits and background runs (in-process client, fakes).

Network tests (real Binance and a real host sandbox) are marked `network`.
"""

import asyncio
import re
import socket
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from application.fakes import FakeClock
from application.test_run_backtest import (
    END,
    NOW,
    START,
    T0,
    FakeSandbox,
    FakeSession,
    build_market,
)
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.tools import BacktestTools
from papertrading.adapters.outbound.storage.memory import MemoryStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.jobs import JobRunner
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.config import Settings
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.models import Candle
from papertrading.main import build_services, build_tools

HOUR = TIMEFRAME_MS["1h"]
GUIDE = "# Writing a strategy\n\nFake guide text."
RUN_ID = re.compile(r"r-[0-9a-f]{8}")
EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "rsi_mean_reversion.py"


def flip_flop(candle: Candle, view: PortfolioView) -> list[Mapping[str, object]]:
    """Buy and sell every 2 hours: about 100 round trips over the 200 simulated candles."""
    hour = (candle.t - T0) // HOUR
    if hour % 2 == 0 and view.base_total == 0:
        return [{"side": "BUY", "type": "MARKET", "quantity": "0.5"}]
    if hour % 2 == 1 and view.base_total > 0:
        return [{"side": "SELL", "type": "MARKET", "quantity": str(view.base_total)}]
    return []


class CodeSandbox:
    """Picks the strategy by the code string, so two different runs can go in parallel."""

    def __init__(
        self,
        strategies: Mapping[str, Callable[..., Sequence[Mapping[str, object]]]],
        delay_s: float = 0.0,
    ) -> None:
        self._strategies = strategies
        self._delay_s = delay_s

    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: object,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> FakeSession:
        return FakeSession(self._strategies[code], dict(params), None, self._delay_s)


def build_server(
    sandbox: Any = None,
    *,
    max_wait_s: float = 600.0,
) -> FastMCP:
    market = build_market()
    fake = sandbox if sandbox is not None else FakeSandbox()
    registry = RunRegistry(new_id=_ids())
    clock = FakeClock(NOW).__call__
    tools = BacktestTools(
        GetGuide(GUIDE, {"flip": "print('x')"}, market),
        market,
        ValidateStrategy(market, fake, clock),
        RunBacktest(market, fake, registry, clock),
        registry,
        JobRunner(),
        max_wait_s=max_wait_s,
        strategies=StrategyService(MemoryStrategyStore(), fake, market, clock),
    )
    return build_mcp_server(tools)


def _ids() -> Callable[[], str]:
    counter = iter(range(1, 100_000))
    return lambda: f"r-{next(counter):08x}"


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def call(server: FastMCP, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async with create_connected_server_and_client_session(server) as client:
        result = await client.call_tool(name, arguments)
    print(
        f"\n[{name} {arguments.get('symbol', arguments.get('run_id', ''))}] "
        f"isError={result.isError}\n{text_of(result)}\n"
    )
    return result


def run_args(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "code": "x",
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "start": str(START),
        "end": str(END),
    }
    base.update(overrides)
    return base


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S")


async def poll_run(server: FastMCP, run_id: str, want: str, tries: int = 400) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for _ in range(tries):
        result = await call(server, "get_run", {"run_id": run_id})
        data = result.structuredContent or {}
        if data.get("status") == want or data.get("status") == "failed":
            return data
        await asyncio.sleep(0.05)
    return data


# ---------- check 1: run_backtest input errors ----------


async def test_unknown_symbol_btcustd_is_a_tool_error_and_next_call_works() -> None:
    server = build_server()
    bad = await call(server, "run_backtest", run_args(symbol="BTCUSTD"))
    assert bad.isError
    text = text_of(bad)
    assert text.startswith("error unknown_symbol: ")
    assert "Hint: " in text and "BTCUSDT" in text
    assert "\n" not in text
    after = await call(server, "list_data", {})
    assert not after.isError


async def test_timeframe_2h_is_a_tool_error_with_allowed_values() -> None:
    server = build_server()
    bad = await call(server, "run_backtest", run_args(timeframe="2h"))
    assert bad.isError
    text = text_of(bad)
    assert text.startswith("error invalid_request: Invalid 'timeframe'.")
    assert "timeframe must be one of" in text and "1h" in text
    assert not (await call(server, "list_data", {})).isError


async def test_start_after_end_is_a_tool_error() -> None:
    server = build_server()
    bad = await call(server, "run_backtest", run_args(start=str(END), end=str(START)))
    assert bad.isError
    assert text_of(bad).startswith("error invalid_request: Invalid 'start'.")
    assert "start must be before end" in text_of(bad)
    assert not (await call(server, "list_data", {})).isError


async def test_iso_dates_with_and_without_z_parse_to_the_same_run() -> None:
    server = build_server()
    plain = await call(server, "run_backtest", run_args(start=iso(START), end=iso(END)))
    zulu = await call(server, "run_backtest", run_args(start=iso(START) + "Z", end=iso(END) + "Z"))
    assert not plain.isError and not zulu.isError
    assert text_of(plain).splitlines()[0].endswith(": done")
    assert text_of(zulu).splitlines()[0].endswith(": done")
    assert (plain.structuredContent or {})["start"] == (zulu.structuredContent or {})["start"]


async def test_date_only_inside_stored_range_works() -> None:
    server = build_server()
    ok = await call(server, "run_backtest", run_args(start="2023-12-05", end="2023-12-13"))
    assert not ok.isError
    assert text_of(ok).splitlines()[0].endswith(": done")


async def test_date_2026_outside_stored_data_gives_clear_result() -> None:
    server = build_server()
    res = await call(server, "run_backtest", run_args(start="2026-01-01", end="2026-01-02"))
    text = text_of(res)
    assert "error" in text or "failed" in text
    assert not (await call(server, "list_data", {})).isError


async def test_strategy_syntax_error_at_load_is_failed_run_with_line_and_hint() -> None:
    err = DomainError(
        ErrorInfo(
            code="strategy_syntax",
            message="SyntaxError: invalid syntax",
            hint="fix the syntax at the line shown",
            details={"line": "3"},
        )
    )
    server = build_server(FakeSandbox(load_error=err))
    res = await call(server, "run_backtest", run_args())
    text = text_of(res)
    assert not res.isError
    assert text.splitlines()[0].endswith(": failed")
    assert (
        "error strategy_syntax: SyntaxError: invalid syntax (line 3). "
        "Hint: fix the syntax at the line shown"
    ) in text
    assert not (await call(server, "list_data", {})).isError


async def test_strategy_exception_at_candle_50_keeps_partial_metrics_and_line() -> None:
    server = build_server(FakeSandbox(fail_at=50))
    res = await call(server, "run_backtest", run_args())
    text = text_of(res)
    assert not res.isError
    assert text.splitlines()[0].endswith(": failed")
    assert (
        "error strategy_exception: ZeroDivisionError: division by zero (line 12). "
        "Hint: guard the division, for example with `if denominator > 0`"
    ) in text
    assert "total return" in text
    assert len(text.splitlines()) <= 15
    assert not (await call(server, "list_data", {})).isError


async def test_percent_and_quantity_in_one_intent_is_rejected_by_engine() -> None:
    # The real SDK raises for ctx.buy(quantity=1, percent=50); see the network test below.
    # With fakes, the engine receives both keys and must not crash the run.
    def both(candle: Candle, view: PortfolioView) -> list[Mapping[str, object]]:
        if (candle.t - T0) // HOUR == 1:
            return [{"side": "BUY", "type": "MARKET", "quantity": "1", "percent": "50"}]
        return []

    server = build_server(FakeSandbox(strategy=both))
    res = await call(server, "run_backtest", run_args())
    text = text_of(res)
    assert not res.isError
    assert ": done" in text or ": failed" in text
    assert len(text.splitlines()) <= 15 and len(text) <= 1500


# ---------- check 2: get_run ----------


async def test_get_run_unknown_id_is_tool_error_with_hint() -> None:
    server = build_server()
    res = await call(server, "get_run", {"run_id": "r-00000000"})
    assert res.isError
    text = text_of(res)
    assert text.startswith("error run_not_found: No run r-00000000.")
    assert "Hint: " in text
    assert not (await call(server, "list_data", {})).isError


async def test_get_run_trades_paginate_first_50_with_note_and_next_page() -> None:
    server = build_server(FakeSandbox(strategy=flip_flop))
    ran = await call(server, "run_backtest", run_args())
    run_id = (ran.structuredContent or {})["run_id"]
    assert RUN_ID.fullmatch(run_id)

    first = await call(server, "get_run", {"run_id": run_id, "detail": "trades"})
    data = first.structuredContent or {}
    assert data["total"] > 50, data["total"]
    assert len(data["trades"]) == 50
    assert text_of(first).splitlines()[0] == f"trades 1-50 of {data['total']}"

    second = await call(server, "get_run", {"run_id": run_id, "detail": "trades", "offset": 50})
    assert len((second.structuredContent or {})["trades"]) == min(50, data["total"] - 50)
    assert text_of(second).splitlines()[0].startswith("trades 51-")


async def test_get_run_logs_paginate_and_metrics_detail() -> None:
    server = build_server()
    ran = await call(server, "run_backtest", run_args())
    run_id = (ran.structuredContent or {})["run_id"]

    logs = await call(server, "get_run", {"run_id": run_id, "detail": "logs"})
    data = logs.structuredContent or {}
    assert data["total"] > 50 and len(data["logs"]) == 50
    assert text_of(logs).splitlines()[0] == f"logs 1-50 of {data['total']}"

    metrics = await call(server, "get_run", {"run_id": run_id, "detail": "metrics"})
    assert "annual return" in text_of(metrics)
    assert len(text_of(metrics)) <= 1500


async def test_get_run_bad_detail_is_tool_error() -> None:
    server = build_server()
    ran = await call(server, "run_backtest", run_args())
    run_id = (ran.structuredContent or {})["run_id"]
    res = await call(server, "get_run", {"run_id": run_id, "detail": "everything"})
    assert res.isError
    assert text_of(res).startswith("error invalid_request: Invalid 'detail'.")


# ---------- check 3: summary limits ----------


async def test_summary_with_warnings_stays_within_15_lines_and_1500_chars() -> None:
    server = build_server(FakeSandbox(strategy=flip_flop))
    res = await call(server, "run_backtest", run_args())
    text = text_of(res)
    assert "warnings:" in text
    assert len(text.splitlines()) <= 15
    assert len(text) <= 1500


async def test_summary_with_many_rejected_orders_stays_within_limits() -> None:
    def always_sell(candle: Candle, view: PortfolioView) -> list[Mapping[str, object]]:
        return [{"side": "SELL", "type": "MARKET", "quantity": "5"}]

    server = build_server(FakeSandbox(strategy=always_sell))
    res = await call(server, "run_backtest", run_args())
    text = text_of(res)
    assert "order(s) rejected" in text
    assert len(text.splitlines()) <= 15
    assert len(text) <= 1500


async def test_summary_of_failed_run_with_very_long_error_keeps_hint() -> None:
    long_msg = "x" * 3000
    err = DomainError(
        ErrorInfo(
            code="strategy_exception",
            message=long_msg,
            hint="guard the division",
            details={"line": "12"},
        )
    )
    server = build_server(FakeSandbox(load_error=err))
    res = await call(server, "run_backtest", run_args())
    text = text_of(res)
    assert len(text) <= 1500 and len(text.splitlines()) <= 15
    # Observation: the 1500-char cut drops the hint when the message is very long.
    assert "Hint: guard the division" in text, text[-200:]


# ---------- check 4: long run ----------


async def test_long_run_returns_id_running_then_get_run_done() -> None:
    server = build_server(FakeSandbox(delay_s=0.005), max_wait_s=0.01)
    res = await call(server, "run_backtest", run_args())
    assert not res.isError
    text = text_of(res)
    data = res.structuredContent or {}
    run_id = data["run_id"]
    assert RUN_ID.fullmatch(run_id)
    assert data["status"] in ("queued", "running")
    assert text.startswith(f"run {run_id}: ")
    assert "still running after 0.01 s" in text
    assert f"get_run with run_id {run_id}" in text

    final = await poll_run(server, run_id, "done")
    assert final["status"] == "done"


# ---------- check 5: two runs at the same time ----------


async def test_two_concurrent_runs_get_different_ids_and_their_own_results() -> None:
    strategies = {"flip": flip_flop, "twice": _every_other_candle_buy}
    server = build_server(CodeSandbox(strategies))

    alone_flip = await call(server, "run_backtest", run_args(code="flip"))
    alone_twice = await call(server, "run_backtest", run_args(code="twice"))
    first_flip = text_of(alone_flip).split("\n", 1)[1]
    first_twice = text_of(alone_twice).split("\n", 1)[1]
    assert first_flip != first_twice

    both = await asyncio.gather(
        call(server, "run_backtest", run_args(code="flip")),
        call(server, "run_backtest", run_args(code="twice")),
    )
    ids = [(r.structuredContent or {})["run_id"] for r in both]
    assert ids[0] != ids[1]
    assert all(not r.isError for r in both)
    assert text_of(both[0]).split("\n", 1)[1] == first_flip
    assert text_of(both[1]).split("\n", 1)[1] == first_twice
    assert text_of(both[0]).splitlines()[0] == f"run {ids[0]}: done"
    assert text_of(both[1]).splitlines()[0] == f"run {ids[1]}: done"


def _every_other_candle_buy(candle: Candle, view: PortfolioView) -> list[Mapping[str, object]]:
    if (candle.t - T0) // HOUR % 2 == 0 and view.base_total == 0:
        return [{"side": "BUY", "type": "MARKET", "quantity": "0.2"}]
    return []


# ---------- wiring sanity: settings default ----------


def test_default_max_wait_setting_is_600_seconds() -> None:
    assert Settings().backtest_max_wait_s == 600


# ---------- network: real Binance and real host sandbox ----------


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest_asyncio.fixture
async def sandbox_address() -> AsyncIterator[str]:
    port = _free_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pt_sandbox", "--listen", f"tcp:127.0.0.1:{port}"
    )
    try:
        for _ in range(200):
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.05)
                continue
            writer.close()
            break
        yield f"tcp:127.0.0.1:{port}"
    finally:
        process.terminate()
        await process.wait()


@pytest.mark.network
async def test_validate_rsi_example_on_real_btcusdt_under_5s(
    tmp_path: Path, sandbox_address: str
) -> None:
    services = build_services(Settings(data_dir=tmp_path, sandbox_address=sandbox_address))
    server = build_mcp_server(build_tools(services))
    code = EXAMPLE.read_text(encoding="utf-8")
    args = {"code": code, "symbol": "BTCUSDT", "timeframe": "1h"}
    async with create_connected_server_and_client_session(server) as client:
        cold = await client.call_tool("validate_strategy", args)  # downloads the candles
        assert not cold.isError, text_of(cold)
        began = time.monotonic()  # the 5 s target is for validating against stored data
        res = await client.call_tool("validate_strategy", args)
        elapsed = time.monotonic() - began
    print(f"\nvalidate elapsed {elapsed:.2f}s\n{text_of(res)}")
    assert not res.isError, text_of(res)
    assert text_of(res).startswith("ok:")
    assert elapsed < 5.0, f"validate_strategy took {elapsed:.2f}s"


@pytest.mark.network
async def test_real_sdk_percent_plus_quantity_gives_error_with_line(
    tmp_path: Path, sandbox_address: str
) -> None:
    services = build_services(Settings(data_dir=tmp_path, sandbox_address=sandbox_address))
    server = build_mcp_server(build_tools(services))
    code = (
        "from pt_sdk import Context, Strategy\n\n"
        "class Bad(Strategy):\n"
        "    warmup = 0\n\n"
        "    def on_candle(self, ctx: Context) -> None:\n"
        "        ctx.buy(quantity=1, percent=50)\n"
    )
    end = int(time.time() * 1000) // HOUR * HOUR
    start = end - 3 * 24 * HOUR
    async with create_connected_server_and_client_session(server) as client:
        res = await client.call_tool(
            "run_backtest",
            {
                "code": code,
                "symbol": "BTCUSDT",
                "timeframe": "1h",
                "start": str(start),
                "end": str(end),
            },
        )
    text = text_of(res)
    print(f"\n{text}")
    assert not res.isError
    assert text.splitlines()[0].endswith(": failed")
    assert re.search(r"error \w+: .*\(line \d+\)\. Hint: ", text), text
