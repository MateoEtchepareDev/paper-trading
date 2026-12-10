"""F28 margin valuation: the margin accounts watch the pair of every asset they hold or owe, so
their last price is known without another stream. Hand numbers: BTC at 50,000, USDT pair
BTCUSDT, the default margin rules (3x). The fake price port streams a pair only while it is
watched, as the spot live matcher does."""

import asyncio
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from domain.fixtures import BTCUSDT

from application.test_f28_live_orders import SYMBOL, ScriptedStream, market
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.margin import CROSS, MarginService
from papertrading.application.margin_orders import MarginOrders
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.exchange.wallet import Wallets
from papertrading.domain.models import OrderStatus, Side

D = Decimal
T0 = 1_700_000_000_000
PRICES = {"BTC": D("50000")}


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> int:
        return self.now


class FakePrices:
    """The spot live matcher as the margin service sees it: a watched pair streams its price
    while `streaming` is on."""

    def __init__(self) -> None:
        self.watched: set[str] = set()
        self.streaming = True

    async def watch(self, symbol: str) -> None:
        self.watched.add(symbol)

    async def unwatch(self, symbol: str) -> None:
        self.watched.discard(symbol)

    async def wait_for_fresh_book(self, symbol: str, since: int) -> object:
        return object() if self.streaming and symbol in self.watched else None

    def price(self, asset: str) -> Decimal | None:
        if self.streaming and f"{asset}USDT" in self.watched:
            return PRICES.get(asset)
        return None


class FakeSpot:
    def __init__(self, wallets: Wallets) -> None:
        self.wallets = wallets

    async def ensure_started(self) -> None:
        return None

    def write(self, kind: str, mutate: Callable[[], None]) -> None:
        mutate()

    def reload(self) -> None:
        return None


async def _symbols() -> dict[str, Any]:
    return {SYMBOL: BTCUSDT}


class Rig:
    def __init__(self, path: Path, balances: dict[str, Decimal]) -> None:
        self.path = path
        self.db = Database(path)
        self.clock = Clock()
        self.spot = FakeSpot(Wallets(balances))
        self.prices = FakePrices()
        self.stream = ScriptedStream()
        self._build()

    def _build(self) -> None:
        self.service = MarginService(
            SqliteMarginJournal(self.db),
            self.spot,
            self.db.transaction,
            default_margin_rules,
            self.prices.price,
            self.clock,
            None,
            _symbols,
            prices=self.prices,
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

    def wallet_free(self, asset: str) -> Decimal:
        return self.service._books["cross"].wallet.balance(asset).free

    async def book(self, bid: str, ask: str) -> None:
        event = OrderBook(SYMBOL, self.clock.now, ((D(bid), D("1")),), ((D(ask), D("1")),))
        await self.stream.queue.put(event)
        await asyncio.sleep(0.01)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path / "price_watch.db", {"USDT": D("10000"), "BTC": D("1")})


async def test_borrow_buy_then_repay_with_no_other_stream(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "USDT", D("2000"), True)
    await rig.service.borrow(CROSS, "USDT", D("1000"))

    await rig.book("49990", "50000")
    order = await rig.orders.place(market(Side.BUY, "0.1"))
    assert order.status is OrderStatus.FILLED
    assert rig.wallet_free("BTC") == D("0.0999")
    assert "BTCUSDT" in rig.prices.watched

    await rig.service.repay(CROSS, "USDT", D("250"))
    view = await rig.service.view(CROSS)
    assert view["loans"]["USDT"]["principal"] == "3000"


async def test_held_asset_is_watched_and_released_at_zero(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "BTC", D("1"), True)
    assert rig.prices.watched == {"BTCUSDT"}

    await rig.service.transfer(CROSS, "BTC", D("1"), False)
    assert rig.prices.watched == set()


async def test_watches_are_restored_at_recovery(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "BTC", D("1"), True)
    rig.prices.watched.clear()

    await rig.restart()
    assert "BTCUSDT" in rig.prices.watched


async def test_tick_skips_an_unpriced_account_quietly(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "BTC", D("1"), True)
    rig.prices.streaming = False

    await rig.service.tick()

    assert (await rig.service.view(CROSS))["collateral"] == {"BTC": "1"}


async def test_borrow_is_refused_with_a_price_error_when_no_price_comes(rig: Rig) -> None:
    await rig.start()
    await rig.service.transfer(CROSS, "BTC", D("1"), True)
    rig.prices.streaming = False

    with pytest.raises(DomainError) as caught:
        await rig.service.borrow(CROSS, "USDT", D("100"))
    assert caught.value.info.code == "margin_price_unavailable"
    assert caught.value.info.location == "BTC"
