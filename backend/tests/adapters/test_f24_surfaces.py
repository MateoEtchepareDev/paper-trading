"""F24 AC5: MCP and REST list symbols by asset class, add and download Yahoo candles, read them
back and run a backtest on them. Offline: the recorded Yahoo frames replace yfinance."""

from dataclasses import replace
from pathlib import Path
from typing import Any

from adapters.rest.rest_support import BASE_URL, make_services
from application.f24_support import (
    NOW,
    FakeSandbox,
    RecordingDownloader,
    build_market,
    ms,
    standard_frames,
)
from application.fakes import FakeClock
from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.tools import BacktestTools
from papertrading.adapters.outbound.storage.memory import MemoryStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.main import create_app


def yahoo_client(tmp_path: Path) -> TestClient:
    market = build_market(RecordingDownloader(standard_frames()))
    services = replace(make_services(tmp_path / "db.sqlite"), market=market)
    return TestClient(create_app(services), base_url=BASE_URL)


async def call(server: FastMCP, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async with create_connected_server_and_client_session(server) as client:
        return await client.call_tool(name, arguments)


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


def mcp_server() -> tuple[BacktestTools, FastMCP]:
    market = build_market(RecordingDownloader(standard_frames()))
    fake = FakeSandbox()
    clock = FakeClock(NOW).__call__
    registry = RunRegistry()
    guard = GuardService(None, market, clock)
    tools = BacktestTools(
        GetGuide("guide", {}, market, guard),
        market,
        ValidateStrategy(market, fake, clock, guard),
        RunBacktest(market, fake, registry, clock, guard),
        registry,
        JobRunner(),
        max_wait_s=600.0,
        strategies=StrategyService(MemoryStrategyStore(), fake, market, clock),
        guard=guard,
    )
    return tools, build_mcp_server(tools)


def test_ac5_rest_lists_symbols_by_asset_class(tmp_path: Path) -> None:
    client = yahoo_client(tmp_path)

    etfs = client.get("/api/symbols", params={"asset_class": "etf"}).json()

    assert [row["symbol"] for row in etfs] == ["QQQ", "SPY"]
    assert {row["venue"] for row in etfs} == {"yahoo"}
    assert client.get("/api/symbols", params={"asset_class": "futures"}).status_code == 400


def test_ac5_rest_adds_a_yahoo_symbol_and_downloads_it(tmp_path: Path) -> None:
    client = yahoo_client(tmp_path)

    added = client.post("/api/symbols", json={"symbol": "NVDA", "asset_class": "stock"})
    assert added.status_code == 201
    assert added.json()["venue"] == "yahoo"
    assert added.json()["symbol"] == "NVDA"

    body = client.post(
        "/api/data/download",
        json={"symbol": "SPY", "timeframe": "1d", "start": "2026-11-02", "end": "2026-11-10"},
    )
    assert body.status_code == 200
    assert body.json()["downloaded"] == 6

    candles = client.get(
        "/api/data/candles",
        params={
            "symbol": "SPY",
            "timeframe": "1d",
            "start": str(ms(2026, 11, 2)),
            "end": str(ms(2026, 11, 10)),
        },
    ).json()
    assert candles["exchange"] == "yahoo"
    listing = client.get("/api/data")
    assert listing.status_code == 200
    assert isinstance(
        listing.json(), list
    )  # the in-memory candle fake lists nothing; the store tests cover it
    assert candles["count"] == 6


def test_ac5_rest_refuses_a_bad_ticker_with_a_field_error(tmp_path: Path) -> None:
    client = yahoo_client(tmp_path)

    refused = client.post("/api/symbols", json={"symbol": "btc/usd", "asset_class": "stock"})

    assert refused.status_code == 400
    assert refused.json()["error"]["details"]["location"] == "symbol"


async def test_ac5_mcp_lists_symbols_and_gets_candles() -> None:
    tools, server = mcp_server()
    await tools.download_data("SPY", "1d", "2026-11-02", "2026-11-10")

    listed = await call(server, "list_symbols", {"asset_class": "index"})
    assert "^GSPC index (yahoo)" in text_of(listed)
    assert "BTCUSDT" not in text_of(listed)

    candles = await call(
        server,
        "get_candles",
        {"symbol": "SPY", "timeframe": "1d", "start": "2026-11-02", "end": "2026-11-10"},
    )
    assert "6 stored candle(s)" in text_of(candles)


async def test_ac5_mcp_runs_a_backtest_on_a_yahoo_symbol() -> None:
    _, server = mcp_server()
    result = await call(
        server,
        "run_backtest",
        {
            "symbol": "SPY",
            "timeframe": "1d",
            "start": "2026-11-02",
            "end": "2026-11-10",
            "code": "def on_candle(ctx):\n    pass\n",
        },
    )
    assert not result.isError
    assert "SPY" in text_of(result)
