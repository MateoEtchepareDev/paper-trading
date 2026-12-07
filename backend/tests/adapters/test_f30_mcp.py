"""F30 MCP: get_briefing is listed, returns the same text and values as the service, reports
failures with codes and hints, and get_guide lists it under Agents."""

from pathlib import Path
from typing import Any

from adapters.test_f15_mcp import base_tools, call, text_of
from application.briefing_support import NOW, FakeMarket, store
from application.paper_support import Clock, book_event, make_book
from mcp.shared.memory import create_connected_server_and_client_session

from papertrading.adapters.inbound.mcp.agent_tools import BriefingTools
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.application.briefing import BriefingService
from papertrading.application.tickers import TickerService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService


async def _server(tmp_path: Path) -> tuple[Any, Any]:
    clock = Clock(NOW)
    book, _, _ = make_book(tmp_path / "paper.sqlite", clock)
    await book.ensure_started()
    await book.live.handle(book_event(NOW, asks=[("61842.50", "2")], bids=[("61842.00", "3")]))
    market = FakeMarket(store())
    trading = Trading(book, TickerService(market, clock.__call__, market))
    briefing = BriefingService(trading, WalletService(book), clock.__call__, 0.05)
    server = build_mcp_server(
        base_tools(tmp_path / "db.sqlite"), None, None, None, None, BriefingTools(briefing)
    )
    return server, book


async def test_get_briefing_is_listed_with_its_arguments(tmp_path: Path) -> None:
    server, book = await _server(tmp_path)
    async with create_connected_server_and_client_session(server) as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
    schema = listed["get_briefing"].inputSchema
    assert {"symbols", "timeframe", "account", "detail", "max_tokens"} <= set(schema["properties"])
    await book.close()


async def test_get_briefing_returns_the_text_and_the_values(tmp_path: Path) -> None:
    server, book = await _server(tmp_path)
    result = await call(server, "get_briefing", {"symbols": ["BTCUSDT"], "timeframe": "15m"})
    assert not result.isError
    text = text_of(result)
    assert text.startswith("BRIEFING")
    structured = result.structuredContent or {}
    assert structured["text"] == text
    assert structured["chars"] == len(text)
    assert structured["symbols"] == ["BTCUSDT"]
    assert structured["values"]["market"]["last"] == "61,842.10"
    await book.close()


async def test_get_briefing_failures_carry_codes_and_hints(tmp_path: Path) -> None:
    server, book = await _server(tmp_path)
    unknown = await call(server, "get_briefing", {"symbols": ["NOPEUSDT"]})
    assert unknown.isError
    assert "unknown_symbol" in text_of(unknown)
    bad = await call(server, "get_briefing", {"symbols": ["BTCUSDT"], "timeframe": "7m"})
    assert bad.isError
    assert "invalid_request" in text_of(bad) and "Hint" in text_of(bad)
    await book.close()


async def test_get_guide_lists_get_briefing_under_agents(tmp_path: Path) -> None:
    server, book = await _server(tmp_path)
    text = text_of(await call(server, "get_guide", {}))
    assert "Agents: get_briefing(" in text
    await book.close()
