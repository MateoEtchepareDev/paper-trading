"""F15 MCP market tools: get_market with no symbol lists the top 20 USDT markets; with a symbol it
shows the 24h stats, the book and the last trades."""

from decimal import Decimal
from pathlib import Path

from application.paper_support import Clock, FakeTickerSource, book_event, make_book, trade
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.application.ports import Ticker
from papertrading.application.tickers import TickerService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService

D = Decimal


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def test_get_market_lists_the_top_markets_and_one_symbol_with_its_trades(
    tmp_path: Path,
) -> None:
    clock = Clock(1000)
    book, _, _ = make_book(tmp_path / "paper.sqlite", clock)
    await book.ensure_started()
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    rows = [
        Ticker("BTCUSDT", D("100"), D("1.25"), D("101"), D("98"), D("5000000")),
        Ticker("ETHUSDT", D("20"), D("-0.5"), D("21"), D("19"), D("900")),
    ]
    source = FakeTickerSource(rows, [trade(990, "99", "0.2", tid="r1")])
    server = FastMCP("market-test")
    trading = Trading(book, TickerService(source, clock))
    TradingTools(trading, WalletService(book)).register(server)
    async with create_connected_server_and_client_session(server) as client:
        top = await client.call_tool("get_market", {})
        one = await client.call_tool("get_market", {"symbol": "BTCUSDT"})
    assert "top 20 USDT markets by 24h quote volume" in text_of(top)
    assert "BTCUSDT last 100; 24h +1.25%" in text_of(top)
    assert "ETHUSDT last 20; 24h -0.50%" in text_of(top)
    assert "24h +1.25%, high 101, low 98, quote volume 5000000 USDT" in text_of(one)
    assert "last trades:" in text_of(one)
    assert "SELL 0.2 @ 99" in text_of(one)
    await book.close()
