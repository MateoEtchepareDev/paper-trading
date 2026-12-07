"""Cached public market data for the paper market view: one symbol's 24h ticker for 2 s, and the
top USDT markets by 24h quote volume for 60 s. Recent trades are not cached."""

from collections.abc import Callable
from decimal import Decimal

from papertrading.application.ports import Ticker, TickerSource
from papertrading.domain.exchange.book import PublicTrade

TICKER_TTL_MS = 2_000
TOP_TTL_MS = 60_000
TOP_COUNT = 20


class TickerService:
    def __init__(self, source: TickerSource, clock: Callable[[], int]) -> None:
        self._source = source
        self._clock = clock
        self._tickers: dict[str, tuple[int, Ticker]] = {}
        self._top: tuple[int, list[Ticker]] | None = None

    async def ticker(self, symbol: str) -> Ticker:
        now = self._clock()
        cached = self._tickers.get(symbol)
        if cached is not None and now - cached[0] < TICKER_TTL_MS:
            return cached[1]
        fresh = await self._source.fetch_ticker(symbol)
        self._tickers[symbol] = (now, fresh)
        return fresh

    async def top(self) -> list[Ticker]:
        now = self._clock()
        if self._top is not None and now - self._top[0] < TOP_TTL_MS:
            return self._top[1]
        everything = await self._source.fetch_tickers()
        ranked = sorted(everything, key=lambda t: t.quote_volume or Decimal(0), reverse=True)[
            :TOP_COUNT
        ]
        self._top = (now, ranked)
        return ranked

    async def trades(self, symbol: str, limit: int = 5) -> list[PublicTrade]:
        return await self._source.fetch_trades(symbol, limit)
