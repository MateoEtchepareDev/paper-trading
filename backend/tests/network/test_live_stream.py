import asyncio
import time
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest

from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.market_data.ccxt_stream import CcxtBinanceStream
from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.ports import MarketStream, StreamEvent, StreamState
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import OrderRequest, OrderStatus, OrderType, Side

pytestmark = pytest.mark.network

SYMBOL = "BTCUSDT"
D = Decimal


class CountingStream:
    """Passes the live stream through and records when each order book update arrived."""

    def __init__(self, inner: MarketStream) -> None:
        self._inner = inner
        self.book_times: list[float] = []

    async def subscribe(self, symbol: str) -> None:
        await self._inner.subscribe(symbol)

    async def unsubscribe(self, symbol: str) -> None:
        await self._inner.unsubscribe(symbol)

    async def events(self) -> AsyncIterator[StreamEvent]:
        async for event in self._inner.events():
            if isinstance(event, OrderBook):
                self.book_times.append(time.monotonic())
            yield event

    async def close(self) -> None:
        await self._inner.close()


async def _first_book(service: LiveMatchingService) -> OrderBook:
    # A tight polling loop starves the ccxt.pro socket on Windows, so poll every 0.1 s.
    for _ in range(300):
        book = service.latest_book(SYMBOL)
        if book is not None:
            return book
        await asyncio.sleep(0.1)
    raise AssertionError("no order book arrived within 30 s")


async def test_live_btcusdt_book_updates_and_market_buy_against_it() -> None:
    info = (await CcxtBinanceSource().fetch_symbols())[SYMBOL]
    stream = CountingStream(CcxtBinanceStream())
    wallet = Wallet({"USDT": D("1000"), "BTC": D("0")})
    account = Account(wallet, {SYMBOL: info}, FeeSchedule(), owner_id="live-test")
    service = LiveMatchingService(stream, account, {SYMBOL: info})
    await service.watch(SYMBOL)
    try:
        await _first_book(service)

        start = time.monotonic()
        await asyncio.sleep(20)
        window = [t for t in stream.book_times if t >= start]
        rate = len(window) / (time.monotonic() - start)
        print(f"AC7 book updates: {len(window)} in 20 s, {rate:.2f} per second")
        assert len(window) >= 20

        book = service.latest_book(SYMBOL)
        assert book is not None
        best_ask = book.asks[0][0]
        last_level = book.asks[-1][0]
        order = await service.place(
            OrderRequest(symbol=SYMBOL, side=Side.BUY, type=OrderType.MARKET, quantity=D("0.0002"))
        )
        assert order.status is OrderStatus.FILLED
        prices = [f.price for f in account.fills()]
        fill_prices = [str(p) for p in prices]
        print(f"AC7 fills {fill_prices} best ask {best_ask} level 20 {last_level}")
        assert prices
        assert all(best_ask <= p <= last_level for p in prices)

        await service.unwatch(SYMBOL)
        assert service.status(SYMBOL).state is StreamState.UNSUBSCRIBED
        frozen_count = len(stream.book_times)
        frozen_book = service.latest_book(SYMBOL)
        await asyncio.sleep(3)
        assert len(stream.book_times) == frozen_count
        assert service.latest_book(SYMBOL) is frozen_book
    finally:
        await service.close()
