import re
from datetime import UTC, datetime
from typing import Any

import pytest
from application.fakes import FakeClock
from application.test_run_backtest import END, NOW, START, T0, FakeSandbox, build_market
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.tools import BacktestTools, parse_time
from papertrading.adapters.outbound.storage.memory import MemoryStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.jobs import JobRunner
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.domain.errors import DomainError

TOOLS = {
    "get_guide",
    "get_positions",
    "set_futures_mode",
    "list_data",
    "download_data",
    "validate_strategy",
    "save_strategy",
    "run_backtest",
    "get_run",
    "list_runs",
    "compare_runs",
    "validate_on_holdout",
    "list_symbols",
    "get_candles",
}
GUIDE = "# Writing a strategy\n\nFake guide text."
RUN_ID = re.compile(r"r-[0-9a-f]{8}")


def build_server(sandbox: FakeSandbox | None = None) -> FastMCP:
    market = build_market()
    fake = sandbox or FakeSandbox()
    registry = RunRegistry(new_id=_ids())
    clock = FakeClock(NOW).__call__
    tools = BacktestTools(
        GetGuide(GUIDE, {"flip": "print('x')"}, market),
        market,
        ValidateStrategy(market, fake, clock),
        RunBacktest(market, fake, registry, clock),
        registry,
        JobRunner(),
        max_wait_s=600.0,
        strategies=StrategyService(MemoryStrategyStore(), fake, market, clock),
    )
    return build_mcp_server(tools)


def _ids() -> Any:
    counter = iter(range(1, 1000))
    return lambda: f"r-{next(counter):08x}"


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def call(server: FastMCP, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async with create_connected_server_and_client_session(server) as client:
        return await client.call_tool(name, arguments)


async def test_ten_tools_are_listed() -> None:
    server = build_server()
    async with create_connected_server_and_client_session(server) as client:
        listed = await client.list_tools()
    assert {tool.name for tool in listed.tools} == TOOLS


async def test_get_guide_returns_guide_and_examples_on_request() -> None:
    server = build_server()
    plain = await call(server, "get_guide", {})
    assert not plain.isError
    assert "Fake guide text" in text_of(plain)
    assert "1h" in (plain.structuredContent or {})["timeframes"]

    with_examples = await call(server, "get_guide", {"include_examples": True})
    assert "print('x')" in text_of(with_examples)


async def test_download_then_validate_then_run_then_get_run() -> None:
    server = build_server()
    downloaded = await call(
        server,
        "download_data",
        {"symbol": "BTCUSDT", "timeframe": "1h", "start": str(T0), "end": str(END)},
    )
    assert not downloaded.isError
    assert text_of(downloaded).startswith("downloaded")

    checked = await call(
        server,
        "validate_strategy",
        {"code": "builtin:flip_flop", "symbol": "BTCUSDT", "timeframe": "1h"},
    )
    assert not checked.isError
    assert text_of(checked).startswith("ok:")

    ran = await call(
        server,
        "run_backtest",
        {
            "code": "builtin:flip_flop",
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": START,
            "end": END,
        },
    )
    assert not ran.isError
    text = text_of(ran)
    assert len(text.splitlines()) <= 15
    assert len(text) <= 1500
    run_id = (ran.structuredContent or {})["run_id"]
    assert RUN_ID.fullmatch(run_id)
    assert text.startswith(f"run {run_id}: done")
    assert "total return" in text
    assert "unseen data" in text

    summary = await call(server, "get_run", {"run_id": run_id})
    assert (summary.structuredContent or {})["status"] == "done"

    metrics = await call(server, "get_run", {"run_id": run_id, "detail": "metrics"})
    assert (metrics.structuredContent or {})["metrics"]["sharpe"] is not None
    assert "annual return" in text_of(metrics)

    trades = await call(server, "get_run", {"run_id": run_id, "detail": "trades"})
    assert (trades.structuredContent or {})["total"] > 0
    assert len((trades.structuredContent or {})["trades"]) <= 50

    logs = await call(server, "get_run", {"run_id": run_id, "detail": "logs", "offset": 0})
    assert (logs.structuredContent or {})["total"] > 0


async def test_failed_strategy_run_shows_error_with_line_and_hint() -> None:
    server = build_server(FakeSandbox(fail_at=50))
    ran = await call(
        server,
        "run_backtest",
        {"code": "x", "symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": END},
    )
    text = text_of(ran)
    assert "failed" in text
    assert "error strategy_exception: ZeroDivisionError: division by zero (line 12)." in text
    assert "Hint: guard the division" in text


async def test_unknown_symbol_is_a_tool_error_with_hint() -> None:
    server = build_server()
    result = await call(
        server,
        "run_backtest",
        {"code": "x", "symbol": "BTCUSD", "timeframe": "1h", "start": START, "end": END},
    )
    assert result.isError
    assert text_of(result).startswith("error unknown_symbol:")
    assert "BTCUSDT" in text_of(result)


async def test_get_run_unknown_id_and_bad_detail_are_tool_errors() -> None:
    server = build_server()
    missing = await call(server, "get_run", {"run_id": "r-00000000"})
    assert missing.isError
    assert text_of(missing).startswith("error run_not_found:")

    bad = await call(server, "get_run", {"run_id": "r-00000000", "detail": "everything"})
    assert bad.isError


async def test_app_keeps_working_after_a_tool_error() -> None:
    server = build_server()
    await call(
        server,
        "run_backtest",
        {"code": "x", "symbol": "NOPE", "timeframe": "1h", "start": START, "end": END},
    )
    result = await call(server, "list_data", {})
    assert not result.isError


def test_parse_time_accepts_ms_digits_and_iso_dates() -> None:
    assert parse_time(START, "start") == START
    assert parse_time(str(START), "start") == START
    expected = int(datetime(2023, 11, 14, tzinfo=UTC).timestamp() * 1000)
    assert parse_time("2023-11-14", "start") == expected


def test_parse_time_rejects_garbage_with_code_and_hint() -> None:
    with pytest.raises(DomainError) as info:
        parse_time("last tuesday", "start")
    assert info.value.info.code == "invalid_request"
    assert info.value.info.hint is not None


def test_order_and_fill_payloads_have_exactly_the_keys_the_guide_documents() -> None:
    import re
    from decimal import Decimal
    from pathlib import Path

    from papertrading.adapters.outbound.sandbox.session import _fill_payload, _order_payload
    from papertrading.domain.models import Fill, Order, OrderSource, OrderStatus, OrderType, Side

    guide = (Path(__file__).parents[2] / "src/papertrading/guide/strategy_guide.md").read_text(
        encoding="utf-8"
    )

    def documented(label: str) -> set[str]:
        start = guide.index(f"- `ctx.{label}`")
        block = guide[start : guide.index("\n- ", start + 3)]
        return set(re.findall(r"`([a-z_]+)`", block.split("keys", 1)[1])) - {"on_fill", "None"}

    order = Order(
        1,
        "pt-1",
        "BTCUSDT",
        Side.SELL,
        OrderType.STOP_LOSS,
        None,
        Decimal("1"),
        None,
        None,
        Decimal("90"),
        None,
        OrderStatus.NEW,
        Decimal("0"),
        Decimal("0"),
        1,
        1,
        OrderSource.STRATEGY,
        None,
    )
    fill = Fill(
        1,
        1,
        "BTCUSDT",
        Side.BUY,
        Decimal("1"),
        Decimal("1"),
        Decimal("1"),
        Decimal("0"),
        "BTC",
        False,
        1,
    )
    order_keys = documented("open_orders") - {
        "NEW",
        "PARTIALLY_FILLED",
        "FILLED",
        "CANCELED",
        "REJECTED",
        "EXPIRED",
    }
    assert set(_order_payload(order)) == order_keys
    assert set(_fill_payload(fill)) == documented("fills")
