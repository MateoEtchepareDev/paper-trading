"""Fake market sources and seeded candles for the F30 briefing tests. Candles are aligned so the
last closed one ends before NOW; a forming candle can be added to check that it is ignored."""

from decimal import Decimal

from domain.agent.synthetic import candles as synthetic

from papertrading.application.ports import Ticker
from papertrading.application.tickers import TIMEFRAME_MS
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.models import Candle

D = Decimal
NOW = (1_700_000_000_000 // 900_000) * 900_000 + 450_000
FRAMES = ("15m", "1h", "4h", "1d")


def candles_for(timeframe: str, count: int = 1000, seed: int = 30) -> list[Candle]:
    step = TIMEFRAME_MS[timeframe]
    end = NOW - NOW % step
    base = synthetic(count, seed, step)
    return [Candle(end - (count - i) * step, c.o, c.h, c.l, c.c, c.v) for i, c in enumerate(base)]


def store() -> dict[str, list[Candle]]:
    return {tf: candles_for(tf) for tf in FRAMES}


class FakeMarket:
    """Candles per timeframe, one ticker and no REST trades; records the timeframes it serves."""

    def __init__(self, data: dict[str, list[Candle]]) -> None:
        self.store = data
        self.candle_calls: list[str] = []

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        self.candle_calls.append(timeframe)
        return [c for c in self.store.get(timeframe, []) if start <= c.t < end]

    async def fetch_ticker(self, symbol: str) -> Ticker:
        return Ticker(symbol, D("61842.10"), D("2.31"), D("62300"), D("60110"), D("1920000000"))

    async def fetch_tickers(self) -> list[Ticker]:
        return [await self.fetch_ticker("BTCUSDT")]

    async def fetch_tickers_for(self, symbols: list[str]) -> list[Ticker]:
        return [await self.fetch_ticker(symbol) for symbol in symbols]

    async def fetch_trades(self, symbol: str, limit: int) -> list[PublicTrade]:
        return []
