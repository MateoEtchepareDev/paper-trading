"""F26 A2 through the MCP protocol: place_order with an attached take profit and stop loss, the
set_position_tpsl tool that replaces them, and a refused closePosition with a quantity.

Hand numbers (the F25 live rig: book 49,990 / 50,000, 10,000 USDT in the owner's account, taker
fee 0.1%): a MARKET BUY 0.1 fills at 50,000 with a fee of 5. Its attached take profit (52,000) and
stop loss (48,000) are then open. set_position_tpsl with a take profit of 55,000 replaces both with
one order. The wallet total is 10,000 - 5 = 9,995 throughout.
"""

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
from papertrading.domain.exchange.wallet import WalletKind, Wallets
from papertrading.domain.models import OrderStatus, OrderType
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


async def _symbols() -> dict[str, Any]:
    return dict(SYMBOLS)


def _text(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def test_attached_tp_sl_over_the_protocol_then_set_position_tpsl_replaces_them(
    tmp_path: Path,
) -> None:
    stream = ScriptedStream()
    wallets = Wallets()
    wallets.spot.credit("USDT", D("10000"))
    wallets.transfer("USDT", D("10000"), WalletKind.SPOT, WalletKind.FUTURES)
    live = FuturesLive(
        SqliteFuturesJournal(Database(tmp_path / "db.sqlite")),
        _symbols,
        lambda: book(TABLE_A),
        lambda: stream,
        FakeMarkStream([]),
        NoFunding(),
        wallets,
        lambda: int(time.time() * 1000),
    )
    await live.start()
    live.service.attach(OWNER)
    live.service.fund(OWNER, D("10000"))
    services: Services = replace(make_services(tmp_path / "db.sqlite"), futures=live)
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
        names = {tool.name for tool in (await client.list_tools()).tools}
        placed = await client.call_tool(
            "place_order",
            {
                "symbol": SYMBOL,
                "side": "BUY",
                "type": "MARKET",
                "quantity": "0.1",
                "market": "futures",
                "take_profit": "52000",
                "stop_loss": "48000",
            },
        )
        await asyncio.sleep(0.05)
        replaced = await client.call_tool(
            "set_position_tpsl", {"symbol": SYMBOL, "take_profit": "55000"}
        )
        refused = await client.call_tool(
            "place_order",
            {
                "symbol": SYMBOL,
                "side": "SELL",
                "type": "STOP_MARKET",
                "quantity": "0.1",
                "stop": "48000",
                "close_position": True,
                "market": "futures",
            },
        )

    assert "set_position_tpsl" in names
    assert not placed.isError, _text(placed)
    account = live.service.account(OWNER)
    assert [o.status for o in account.history() if o.type is OrderType.MARKET] == [
        OrderStatus.FILLED
    ]
    assert not replaced.isError, _text(replaced)
    assert "TAKE_PROFIT_MARKET" in _text(replaced)
    # The attached pair (52,000 and 48,000) is cancelled by the replacement.
    assert [o.status for o in account.history() if o.type is not OrderType.MARKET] == [
        OrderStatus.CANCELED,
        OrderStatus.CANCELED,
    ]
    [tp] = account.open_orders(SYMBOL)
    assert (tp.type, tp.stop_price, tp.close_position) == (
        OrderType.TAKE_PROFIT_MARKET,
        D("55000"),
        True,
    )
    assert refused.isError
    assert "quantity" in _text(refused)
    assert account.wallet.balance("USDT").total == D("9995")
