"""F25 live futures matching test support: the phase A symbol and bracket table, a scripted book
stream, a clock, and one LiveMatchingService + FuturesMatching on a journal file."""

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

from application.f25_support import SYMBOLS, TABLE_A
from application.f25_support import book as bracket_book
from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_live import LiveFutures
from papertrading.application.futures_matching import FundingHistory, FuturesMatching
from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.ports import StreamEvent
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import BookSettings
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures_account import FuturesAccount
from papertrading.domain.exchange.wallet import Wallet, Wallets
from papertrading.domain.models import Candle, Side

D = Decimal
SYMBOL = "BTCUSDT"
OWNER = "bot1"
HOUR = 3_600_000
T0 = 1_800_000_000_000 // (8 * HOUR) * (8 * HOUR)


def new_account(trigger: str = "LAST") -> FuturesAccount:
    bracket = bracket_book(TABLE_A)
    return FuturesAccount(
        SYMBOLS, bracket, FeeSchedule(), "USDT", D("0"), trigger_price_type=trigger
    )


class ScriptedStream:
    """A book and trade stream the test feeds by hand. Subscriptions are recorded."""

    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.queue: asyncio.Queue[StreamEvent] = asyncio.Queue()

    async def subscribe(self, symbol: str) -> None:
        self.subscribed.append(symbol)

    async def unsubscribe(self, symbol: str) -> None:
        self.subscribed.remove(symbol)

    async def events(self) -> AsyncIterator[StreamEvent]:
        while True:
            yield await self.queue.get()

    async def close(self) -> None:
        return None


class Clock:
    def __init__(self, now: int) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


class Rig:
    """Everything a live futures test needs, on one journal file."""

    def __init__(
        self,
        path: Path,
        trigger: str = "LAST",
        now: int = T0,
        history: "FundingHistory | None" = None,
    ) -> None:
        self.db = Database(path)
        self.clock = Clock(now)
        self.stream = ScriptedStream()
        self.marks = FakeMarkStream([])
        self.wallets = Wallets({})
        self.futures = LiveFutures(SqliteFuturesJournal(self.db), lambda: new_account(trigger))
        spot = Account(Wallet({"USDT": D("0")}), SYMBOLS, FeeSchedule(), owner_id="paper")
        self.matching = LiveMatchingService(self.stream, spot, SYMBOLS, BookSettings(), self.clock)
        self.service = FuturesMatching(
            self.futures,
            self.matching,
            self.marks,
            history or NoHistory(),
            self.wallets,
            self.clock,
        )


class NoHistory:
    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[FundingPoint]:
        return []

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        return []


class ScriptedHistory:
    """The public history for recovery: one funding rate and one mark candle per funding time,
    and a count of the calls, so a test can see that recovery reads it once."""

    def __init__(self, rates: dict[int, str], marks: dict[int, str]) -> None:
        self._rates = rates
        self._marks = marks
        self.calls = 0

    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[FundingPoint]:
        self.calls += 1
        return [FundingPoint(t, D(r)) for t, r in self._rates.items() if start < t <= end]

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        self.calls += 1
        return [
            Candle(t, float(m), float(m), float(m), float(m), 0.0)
            for t, m in self._marks.items()
            if start <= t < end
        ]


def levels(rows: list[tuple[str, str]]) -> tuple[tuple[D, D], ...]:
    return tuple((D(p), D(q)) for p, q in rows)


async def feed_book(
    rig: Rig, t: int, bids: list[tuple[str, str]], asks: list[tuple[str, str]]
) -> None:
    rig.clock.now = t
    await rig.matching.handle(OrderBook(SYMBOL, t, levels(bids), levels(asks)))


async def feed_trade(
    rig: Rig, t: int, price: str, qty: str, trade_id: str, side: Side = Side.SELL
) -> None:
    rig.clock.now = t
    await rig.matching.handle(PublicTrade(SYMBOL, t, D(price), D(qty), side, trade_id))
