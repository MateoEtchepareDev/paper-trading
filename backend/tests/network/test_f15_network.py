"""F15 AC7 (network): through MCP against live Binance, a 10 USDT market buy fills inside the live
book; a limit buy 5% below the market stays NEW, is cancelled, and the wallet reconciles with the
ledger. Uses the real public stream and the real exchange rules; no API key."""

import asyncio
import time
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.market_data.ccxt_stream import CcxtBinanceStream
from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.symbol_store import JsonSymbolInfoStore
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.market_data import MarketDataService
from papertrading.application.paper_book import Catalog, PaperBook
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService

pytestmark = pytest.mark.network
SYMBOL = "BTCUSDT"
D = Decimal


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def wait_for_book(book: PaperBook, symbol: str) -> D:
    for _ in range(100):
        current = book.live.latest_book(symbol)
        if current is not None and current.best_bid() is not None:
            return current.best_bid()  # type: ignore[return-value]
        await asyncio.sleep(0.1)
    raise AssertionError("no order book from Binance within 10 s")


async def test_mcp_market_buy_and_a_limit_five_percent_below_against_live_binance(
    tmp_path: Path,
) -> None:
    market = MarketDataService(
        CcxtBinanceSource(),
        ParquetCandleStore(tmp_path / "data"),
        JsonSymbolInfoStore(tmp_path / "data"),
        clock=lambda: int(time.time() * 1000),
    )

    async def catalog() -> Catalog:
        return await market.symbols(), await market.fees()

    book = PaperBook(
        SqliteTradingStore(Database(tmp_path / "paper.db")),
        CcxtBinanceStream,
        catalog,
        lambda: int(time.time() * 1000),
        {"USDT": D("1000")},
    )
    server = FastMCP("paper-trading-ac7")
    TradingTools(Trading(book), WalletService(book)).register(server)
    await book.ensure_started()
    tick = book.symbols[SYMBOL].price_filter.tick_size
    step = book.symbols[SYMBOL].lot_size.step_size

    async with create_connected_server_and_client_session(server) as client:
        filled = await client.call_tool(
            "place_order", {"symbol": SYMBOL, "side": "BUY", "type": "MARKET", "quote": "10"}
        )
        assert not filled.isError, text_of(filled)
        assert "FILLED" in text_of(filled)

        await book.live.watch(SYMBOL)
        best_bid = await wait_for_book(book, SYMBOL)
        limit = (best_bid * D("0.95") / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
        quantity = (D("0.0002") / step).to_integral_value(rounding=ROUND_FLOOR) * step
        resting = await client.call_tool(
            "place_order",
            {
                "symbol": SYMBOL,
                "side": "BUY",
                "type": "LIMIT",
                "quantity": str(quantity),
                "price": str(limit),
                "tif": "GTC",
            },
        )
        assert not resting.isError, text_of(resting)
        assert "NEW LIMIT BUY" in text_of(resting)
        order_id = resting.structuredContent["orders"][0]["order_id"]  # type: ignore[index]

        cancelled = await client.call_tool("cancel_order", {"symbol": SYMBOL, "order_id": order_id})
        assert not cancelled.isError, text_of(cancelled)
        assert "released" in text_of(cancelled)
        await book.live.unwatch(SYMBOL)

        wallet = await client.call_tool("get_wallet", {"wallet": "spot", "history": True})
        assert "ledger:" in text_of(wallet)

    sums: dict[tuple[str, str], list[D]] = {}
    for row in book.ledger(None, 10_000, 0):
        pair = sums.setdefault((row.wallet, row.asset), [D("0"), D("0")])
        pair[0] += row.free_delta
        pair[1] += row.locked_delta
    for balance in book.balances():
        assert sums[(balance.wallet, balance.asset)] == [balance.free, balance.locked]
    await book.close()
