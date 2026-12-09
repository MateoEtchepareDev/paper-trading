"""F25 MCP through the real protocol: set_futures_mode for live, a futures market order, a refused
agent_id, and get_positions with market="futures". Hand numbers: the owner holds 10,000 USDT from
the futures wallet, 10x isolated, taker fee 0.1%. A market buy of 0.1 at the ask 50,000 fills in
full: notional 5,000, margin 500, fee 5.00. The position is 0.1 at entry 50,000 (one-way: BOTH)."""

import asyncio
import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from application.f25_match_support import SYMBOL, ScriptedStream
from application.f25_support import SYMBOLS, TABLE_A, book
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult
from rest_support import make_services

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.inbound.rest.security import allowed_names, mcp_transport_security
from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.brackets import BracketBook
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import WalletKind, Wallets
from papertrading.domain.models import OrderStatus
from papertrading.main import build_tools
from papertrading.services import Services

D = Decimal
OWNER = "manual"


class NoFunding:
    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[Any]:
        return []

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Any]:
        return []


async def _symbols() -> dict[str, SymbolInfo]:
    return dict(SYMBOLS)


def _text(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def test_futures_over_the_protocol_places_an_order_and_lists_the_position(
    tmp_path: Path,
) -> None:
    path = tmp_path / "db.sqlite"
    stream = ScriptedStream()
    brackets: BracketBook = book(TABLE_A)
    wallets = Wallets()
    wallets.spot.credit("USDT", D("10000"))
    wallets.transfer("USDT", D("10000"), WalletKind.SPOT, WalletKind.FUTURES)
    live = FuturesLive(
        SqliteFuturesJournal(Database(path)),
        _symbols,
        lambda: brackets,
        lambda: stream,
        FakeMarkStream([]),
        NoFunding(),
        wallets,
        lambda: int(time.time() * 1000),
    )
    await live.start()
    live.service.attach(OWNER)
    live.service.fund(OWNER, D("10000"))
    services: Services = replace(make_services(path), futures=live)
    trading_tools = TradingTools(cast(Trading, None), cast(WalletService, None), live)
    server = build_mcp_server(
        build_tools(services), mcp_transport_security(allowed_names(())), trading_tools
    )
    now = int(time.time() * 1000)
    await stream.queue.put(
        OrderBook(SYMBOL, now, ((D("49990"), D("1")),), ((D("50000"), D("0.1")),))
    )
    await live.service.watch(SYMBOL)
    await asyncio.sleep(0.05)
    async with create_connected_server_and_client_session(server) as client:
        leverage = await client.call_tool(
            "set_futures_mode", {"symbol": SYMBOL, "leverage": 10, "live": True}
        )
        placed = await client.call_tool(
            "place_order",
            {
                "symbol": SYMBOL,
                "side": "BUY",
                "type": "MARKET",
                "quantity": "0.1",
                "market": "futures",
            },
        )
        await asyncio.sleep(0.05)
        positions = await client.call_tool("get_positions", {"market": "futures"})
        refused = await client.call_tool(
            "place_order",
            {
                "symbol": SYMBOL,
                "side": "BUY",
                "quantity": "0.1",
                "market": "futures",
                "agent_id": "a1",
            },
        )
    assert not leverage.isError
    assert "10x isolated" in _text(leverage)
    assert not placed.isError
    assert "BTCUSDT" in _text(placed)
    account = live.service.account(OWNER)
    assert [o.status for o in account.history()] == [OrderStatus.FILLED]
    assert account.wallet.balance("USDT").free == D("9495")
    assert account.wallet.balance("USDT").locked == D("500")
    assert "BTCUSDT BOTH size 0.1 entry 50000" in _text(positions)  # one-way mode: BOTH
    assert refused.isError
    assert "agent sessions on futures" in _text(refused)
