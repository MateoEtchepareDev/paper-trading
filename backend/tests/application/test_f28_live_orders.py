"""F28 phase A live margin orders, by hand. The cross account: fees 0.1 percent, the default
margin rules (3x: margin call 1.3, liquidation 1.1, hourly rate 0.0001), BTC at 50,000 and a buy
market lock of price x quantity x 1.05.

Scenario (USDT spot 10,000):
- transfer 2,000 USDT to margin: spot 8,000.
- market BUY 0.1 BTC at the ask 50,000: lock 5,250; 2,000 free is short 3,250, borrowed (level
  5,250 / 3,250 = 1.6154, OK). The fill costs 5,000; 250 of the lock comes back. The buy fee is
  0.1 percent of the BTC: 0.0001, so 0.0999 BTC is held.
- 2.5 hours later: interest 3,250 x 0.0001 x 3 hours = 0.975.
- market SELL 0.0999 BTC at the bid 50,000: proceeds 4,995, fee 4.995, so USDT free 5,240.005.
- repay 3,250.975 (interest first, then principal): USDT free 1,989.03.
- transfer 1,989.03 back to spot: spot 9,989.03.
The fees and interest are 5 + 4.995 + 0.975 = 10.97.
"""

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from domain.fixtures import BTCUSDT
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.margin import CROSS, MarginService
from papertrading.application.margin_orders import MarginOrders
from papertrading.application.ports import StreamEvent
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.exchange.wallet import WalletKind, Wallets
from papertrading.domain.models import (
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

D = Decimal
SYMBOL = "BTCUSDT"
T0 = 1_700_000_000_000
H = 3_600_000


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> int:
        return self.now


class ScriptedStream:
    """The book stream: a test puts books on the queue; the matcher consumes them."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[StreamEvent] = asyncio.Queue()

    async def subscribe(self, symbol: str) -> None:
        return None

    async def unsubscribe(self, symbol: str) -> None:
        return None

    async def events(self) -> AsyncIterator[StreamEvent]:
        while True:
            yield await self.queue.get()

    async def close(self) -> None:
        return None


class FakeSpot:
    """The spot side of PaperBook without its persistence: write applies the change."""

    def __init__(self, wallets: Wallets) -> None:
        self.wallets = wallets
        self.writes: list[str] = []

    async def ensure_started(self) -> None:
        return None

    def write(self, kind: str, mutate: Any) -> None:
        mutate()
        self.writes.append(kind)

    def reload(self) -> None:
        return None


async def _symbols() -> dict[str, Any]:
    return {SYMBOL: BTCUSDT}


class Rig:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.db = Database(path)
        self.clock = Clock()
        self.prices: dict[str, Decimal] = {"BTC": D("50000")}
        self.spot = FakeSpot(Wallets({"USDT": D("10000")}))
        self.stream = ScriptedStream()
        self._build()

    def _build(self) -> None:
        self.service = MarginService(
            SqliteMarginJournal(self.db),
            self.spot,
            self.db.transaction,
            default_margin_rules,
            lambda asset: self.prices.get(asset),
            self.clock,
            None,
            _symbols,
        )
        self.orders = MarginOrders(self.service, lambda: self.stream, self.clock)

    async def start(self) -> None:
        await self.service.start()
        await self.orders.start()

    async def restart(self) -> None:
        await self.orders.close()
        self.db = Database(self.path)
        self.stream = ScriptedStream()
        self._build()
        await self.start()

    def free(self, asset: str) -> Decimal:
        return self.spot.wallets.spot.balance(asset).free

    def wallet_free(self, asset: str) -> Decimal:
        return self.service._books["cross"].wallet.balance(asset).free

    def rows(self) -> int:
        return len(SqliteMarginJournal(self.db).load("cross"))

    async def book(self, bid: str, ask: str) -> None:
        """A book event on the stream, for the matcher to see before the next order."""
        event = OrderBook(
            SYMBOL,
            self.clock.now,
            ((D(bid), D("1")),),
            ((D(ask), D("1")),),
        )
        await self.stream.queue.put(event)
        await asyncio.sleep(0.01)


def market(side: Side, quantity: str) -> OrderRequest:
    return OrderRequest(
        symbol=SYMBOL,
        side=side,
        type=OrderType.MARKET,
        quantity=D(quantity),
        source=OrderSource.LLM,
    )


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path / "margin.db")


async def test_buy_auto_borrows_then_interest_sell_repay_and_transfer_back(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "USDT", D("2000"), True)
    assert rig.free("USDT") == D("8000")

    await rig.book("49990", "50000")
    order = await rig.orders.place(market(Side.BUY, "0.1"))
    assert order.status is OrderStatus.FILLED
    view = await rig.service.view(CROSS)
    # Borrowed 3,250 USDT; the wallet holds 0.0999 BTC and 250 USDT.
    assert view["loans"] == {"USDT": {"principal": "3250", "interest": "0"}}
    assert rig.wallet_free("BTC") == D("0.0999")
    assert rig.wallet_free("USDT") == D("250")
    assert float(view["level"]) == pytest.approx(5245 / 3250, abs=1e-6)

    # 2.5 hours later: interest is charged for 3 started hours.
    rig.clock.now = T0 + 2 * H + H // 2
    await rig.service.tick()
    view = await rig.service.view(CROSS)
    assert view["loans"] == {"USDT": {"principal": "3250", "interest": "0.975"}}
    assert view["interest_charged"] == "0.975"

    await rig.book("50000", "50010")
    sold = await rig.orders.place(market(Side.SELL, "0.0999"))
    assert sold.status is OrderStatus.FILLED
    assert rig.wallet_free("BTC") == D("0")
    assert rig.wallet_free("USDT") == D("5240.005")

    await rig.service.repay(CROSS, "USDT", D("3250.975"))
    view = await rig.service.view(CROSS)
    assert view["loans"] == {}
    assert rig.wallet_free("USDT") == D("1989.03")

    await rig.service.transfer(CROSS, "USDT", D("1989.03"), False)
    assert rig.free("USDT") == D("9989.03")
    assert (await rig.service.view(CROSS))["collateral"] == {}
    assert rig.spot.writes.count("margin_transfer") == 2  # the tick moves no spot cash


async def test_a_restart_gives_the_same_account_and_orders(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "USDT", D("2000"), True)
    await rig.book("49990", "50000")
    await rig.orders.place(market(Side.BUY, "0.1"))
    rig.clock.now = T0 + 2 * H + H // 2
    await rig.service.tick()
    before = await rig.service.view(CROSS)
    rows = rig.rows()

    await rig.restart()
    after = await rig.service.view(CROSS)
    assert after == before
    assert rig.wallet_free("USDT") == D("250")
    assert rig.wallet_free("BTC") == D("0.0999")
    # No second charge: the same time again changes nothing, and nothing is journaled.
    await rig.service.tick()
    assert (await rig.service.view(CROSS))["interest_charged"] == "0.975"
    assert rig.rows() == rows


async def test_a_resting_limit_order_survives_a_restart_and_cancels(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "USDT", D("2000"), True)
    await rig.book("49990", "50000")
    limit = OrderRequest(
        symbol=SYMBOL,
        side=Side.BUY,
        type=OrderType.LIMIT,
        quantity=D("0.01"),
        price=D("40000"),
        time_in_force=TimeInForce.GTC,
        source=OrderSource.LLM,
    )
    order = await rig.orders.place(limit)
    assert order.status is OrderStatus.NEW
    # The lock is 40,000 x 0.01 = 400 USDT, all of it from the margin wallet (no borrow).
    assert rig.wallet_free("USDT") == D("1600")
    assert (await rig.service.view(CROSS))["loans"] == {}

    await rig.restart()
    assert [o.order_id for o in rig.orders.open_orders()] == [order.order_id]
    assert rig.wallet_free("USDT") == D("1600")

    canceled = await rig.orders.cancel(order.order_id)
    assert canceled.status is OrderStatus.CANCELED
    assert rig.wallet_free("USDT") == D("2000")
    assert rig.orders.open_orders() == []


async def test_a_liquidation_cancels_the_live_orders_and_returns_the_rest(rig: Rig) -> None:
    # After the buy: 250 USDT and 0.0999 BTC against 3,250 owed. A resting sell of 0.05 BTC at
    # 60,000 locks part of the BTC. At BTC 33,000 the assets are 250 + 3,296.70 = 3,546.70, so the
    # level is 3,546.70 / 3,250 = 1.0913, at or under the liquidation 1.1. The fee is 2% of 3,250
    # = 65, so 3,546.70 - 3,250 - 65 = 231.70 USDT goes back to spot.
    await rig.start()
    await rig.service.transfer(CROSS, "USDT", D("2000"), True)
    await rig.book("49990", "50000")
    await rig.orders.place(market(Side.BUY, "0.1"))
    await rig.book("49990", "50000")
    resting = OrderRequest(
        symbol=SYMBOL,
        side=Side.SELL,
        type=OrderType.LIMIT,
        quantity=D("0.05"),
        price=D("60000"),
        time_in_force=TimeInForce.GTC,
        source=OrderSource.LLM,
    )
    order = await rig.orders.place(resting)
    assert rig.wallet_free("BTC") == D("0.0499")

    rig.prices["BTC"] = D("33000")
    await rig.service.tick()
    view = await rig.service.view(CROSS)
    assert view["liquidations"] == 1
    assert view["bad_debt"] == "0"
    assert view["loans"] == {}
    assert view["collateral"] == {}
    assert rig.free("USDT") == D("8231.7")
    assert rig.orders.open_orders() == []
    assert rig.orders.order(order.order_id).status is OrderStatus.CANCELED


async def test_refusals_write_nothing(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "USDT", D("2000"), True)
    await rig.book("49990", "50000")

    # A buy of 0.2 BTC locks 10,500; 8,500 is short, and the most that can be borrowed is
    # 2,000 / (1.3 - 1) = 6,666.66..., so the order is refused with insufficient_balance.
    rows = rig.rows()
    with pytest.raises(DomainError) as big:
        await rig.orders.place(market(Side.BUY, "0.2"))
    assert big.value.info.code == "insufficient_balance"
    assert rig.orders.open_orders() == []
    assert rig.rows() == rows
    assert (await rig.service.view(CROSS))["loans"] == {}

    await rig.book("49990", "50000")
    await rig.orders.place(market(Side.BUY, "0.1"))
    # Only 250 USDT is free: more than that cannot leave the margin wallet.
    with pytest.raises(DomainError) as free:
        await rig.service.transfer(CROSS, "USDT", D("1000"), False)
    assert free.value.info.code == "margin_collateral_insufficient"
    # 0.05 BTC out leaves 250 + 2,495 = 2,745 against 3,250 owed: level 0.84, under the call.
    with pytest.raises(DomainError) as level:
        await rig.service.transfer(CROSS, "BTC", D("0.05"), False)
    assert level.value.info.code == "margin_level_too_low"
    with pytest.raises(DomainError) as repay:
        await rig.service.repay(CROSS, "USDT", D("4000"))
    assert repay.value.info.code == "margin_repay_too_large"
    # A manual borrow of 7,000 leaves 5,245 + 7,000 over 3,250 + 7,000 owed: level 1.2 (refused).
    with pytest.raises(DomainError) as borrow:
        await rig.service.borrow(CROSS, "USDT", D("7000"))
    assert borrow.value.info.code == "margin_level_too_low"


async def test_wallet_service_moves_the_margin_wallet_with_spot(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "wallet.db")
    await rig.start()
    wallets = WalletService(cast(Any, rig.spot), None, rig.service)
    await wallets.transfer("USDT", D("1500"), WalletKind.SPOT, WalletKind.MARGIN)
    held = await wallets.balances(WalletKind.MARGIN)
    assert [(b.asset, b.free) for b in held] == [("USDT", D("1500"))]
    assert rig.free("USDT") == D("8500")
    with pytest.raises(DomainError):
        await wallets.transfer("USDT", D("1"), WalletKind.FUTURES, WalletKind.MARGIN)


async def test_margin_orders_through_the_mcp_protocol(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "USDT", D("2000"), True)
    server = FastMCP("margin-orders-test")
    tools = TradingTools(
        cast(Trading, None), cast(WalletService, None), None, None, margin_orders=rig.orders
    )
    tools.register(server)
    await rig.book("49990", "50000")
    async with create_connected_server_and_client_session(server) as client:
        placed = await client.call_tool(
            "place_order",
            {
                "symbol": SYMBOL,
                "side": "BUY",
                "quantity": "0.01",
                "price": "40000",
                "market": "margin",
            },
        )
        assert not placed.isError
        assert "margin order 1 BTCUSDT BUY LIMIT NEW" in _text(placed)
        listed = await client.call_tool("get_orders", {"market": "margin"})
        assert "margin order 1 BTCUSDT BUY LIMIT NEW" in _text(listed)
        canceled = await client.call_tool("cancel_order", {"order_id": 1, "market": "margin"})
        assert not canceled.isError
        assert "canceled margin order 1" in _text(canceled)
        empty = await client.call_tool("get_orders", {"market": "margin"})
        assert "no open margin orders" in _text(empty)
        refused = await client.call_tool(
            "place_order",
            {
                "symbol": SYMBOL,
                "side": "BUY",
                "quantity": "0.01",
                "market": "margin",
                "agent_id": "a1",
            },
        )
        assert refused.isError
    assert rig.wallet_free("USDT") == D("2000")


def _text(result: Any) -> str:
    return "\n".join(c.text for c in result.content if hasattr(c, "text"))
