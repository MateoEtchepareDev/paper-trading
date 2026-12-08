"""F34 test support: agent reports over the F31 harness (fake closed candles, a fake book, a session
store). The report's market is a stub with the stored closes, the BTCUSDT rules,
and a 0.1% taker fee.

Candle i opens at BASE + i * STEP. A session started at NOW wakes on candle 600; `step(k)` is the
poll of candle 600 + k with a fresh book at the close of that candle.
"""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from domain.fixtures import BTCUSDT

from application.f31_support import (
    BASE,
    NOW,
    STEP,
    SYMBOL,
    FakeCandles,
    Harness,
    at,
    build,
    closed_at,
    request,
)
from application.f33_support import FakeStrategies, Supervised
from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from application.paper_support import book_event
from application.test_run_backtest import FakeSandbox
from papertrading.application.agent_reports import AgentReports
from papertrading.application.market_data import MarketDataService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.models import Candle, OrderRequest, OrderType, Side

D = Decimal
WAKE = 600
TAKER = D("0.001")
HOUR_MS = 3_600_000


class StubMarket:
    """Stored candles are the F31 closes; the rules and fees are fixed."""

    def __init__(self, candles: FakeCandles, stored: bool = True) -> None:
        self._candles = candles
        self._stored = stored

    def read_stored(self, symbol: str, timeframe: str, start: int, end: int) -> list[Candle]:
        if not self._stored:
            return []
        return [self._candles.candle(i) for i in range(3000) if start <= at(i) < end]

    async def symbol_info(self, symbol: str) -> Any:
        return BTCUSDT

    async def fees(self) -> dict[str, FeeSchedule]:
        return {SYMBOL: FeeSchedule(taker=TAKER)}


class CountingSource(FakeCandles):
    """The closed candles over REST: counts the fetches and can hide candles by open index."""

    def __init__(self, base: FakeCandles, hidden: Sequence[int] = ()) -> None:
        super().__init__()
        self.prices = base.prices
        self._base = base
        self.hidden = set(hidden)
        self.fetches = 0

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        self.fetches += 1
        found = await self._base.fetch_candles(symbol, timeframe, start, end)
        return [c for c in found if (c.t - BASE) // STEP not in self.hidden]


def reports_for(
    h: Harness | Supervised,
    *,
    market: Any = None,
    source: Any = None,
    stored: bool = True,
    backtest_market: Any = None,
    sandbox: Any = None,
    saved: Sequence[tuple[str, int]] = (("trend", 2),),
    registry: Any = None,
) -> AgentReports:
    stub = market if market is not None else StubMarket(h.candles, stored)
    backtests = RunBacktest(
        backtest_market if backtest_market is not None else stub,  # pyright: ignore[reportArgumentType]
        sandbox or FakeSandbox(),
        RunRegistry(),
        h.clock,
    )
    return AgentReports(
        h.store,
        stub,
        source if source is not None else h.candles,
        h.live,
        backtests,
        FakeStrategies(saved),  # pyright: ignore[reportArgumentType]
        registry if registry is not None else RunRegistry(),
        h.clock,
    )


def backtest_market(candles: Sequence[Candle], now: int) -> MarketDataService:
    """A real market for the F10 backtest: the one-minute candles in a fake source."""
    source = FakeSource({SYMBOL: BTCUSDT}, now)
    source.add(SYMBOL, "1m", list(candles))
    return MarketDataService(source, MemoryCandleStore(), MemorySymbolStore(), clock=FakeClock(now))


async def book(h: Harness, ask: str, bid: str | None = None) -> None:
    await h.paper.live.handle(book_event(h.clock.now, [(ask, "1000")], [(bid or ask, "1000")]))


async def step(h: Harness, k: int, ask: str = "100", bid: str | None = None) -> None:
    """The poll of candle WAKE + k, with a fresh book at `ask` (buys) and `bid` (sells)."""
    h.clock.now = closed_at(WAKE + k)
    await book(h, ask, bid)
    await h.agents.poll_all()


async def start(h: Harness, quote: str = "200", timeframe: str = "1m") -> str:
    view = await h.agents.start(request(quote, timeframe=timeframe, silent_pause=False))
    return view.record.config.agent_id


def buy(quantity: str) -> OrderRequest:
    return OrderRequest(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D(quantity))


def sell(quantity: str) -> OrderRequest:
    return OrderRequest(SYMBOL, Side.SELL, OrderType.MARKET, quantity=D(quantity))


__all__ = [
    "BASE",
    "HOUR_MS",
    "NOW",
    "STEP",
    "SYMBOL",
    "TAKER",
    "WAKE",
    "CountingSource",
    "StubMarket",
    "backtest_market",
    "book",
    "build",
    "buy",
    "reports_for",
    "sell",
    "start",
    "step",
]
