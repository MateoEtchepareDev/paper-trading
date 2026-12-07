"""Cached public market data for the paper market view. One symbol's 24h ticker is cached for 2 s,
all USDT-or-other markets for 10 s and the top USDT markets for 60 s. Candles are cached per symbol
and timeframe for one candle length; they come from the exchange and never reach the backtest
store. Recent trades are not cached."""

from collections.abc import Callable, Sequence
from decimal import Decimal

from papertrading.application.ports import ClosedCandleSource, Ticker, TickerSource
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.models import Candle

TICKER_TTL_MS = 2_000
ALL_TTL_MS = 10_000
TOP_TTL_MS = 60_000
TOP_COUNT = 20
CANDLE_WINDOW = 1_000
TIMEFRAME_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


class TickerService:
    def __init__(
        self,
        source: TickerSource,
        clock: Callable[[], int],
        candles: ClosedCandleSource | None = None,
    ) -> None:
        self._source = source
        self._candles_source = candles
        self._clock = clock
        self._tickers: dict[str, tuple[int, Ticker]] = {}
        self._all: tuple[int, list[Ticker]] | None = None
        self._top: tuple[int, list[Ticker]] | None = None
        self._candles: dict[tuple[str, str], tuple[int, list[Candle]]] = {}

    async def ticker(self, symbol: str) -> Ticker:
        now = self._clock()
        cached = self._tickers.get(symbol)
        if cached is not None and now - cached[0] < TICKER_TTL_MS:
            return cached[1]
        fresh = await self._source.fetch_ticker(symbol)
        self._tickers[symbol] = (now, fresh)
        return fresh

    async def tickers(self, symbols: Sequence[str], max_age_ms: int) -> dict[str, Ticker]:
        """The tickers of `symbols`, each at most `max_age_ms` old. The stale ones are fetched in
        one call. Symbols the source does not know are left out of the result."""
        now = self._clock()
        stale = [
            s
            for s in dict.fromkeys(symbols)
            if (s not in self._tickers) or now - self._tickers[s][0] >= max_age_ms
        ]
        if stale:
            for fresh in await self._source.fetch_tickers_for(stale):
                self._tickers[fresh.symbol] = (now, fresh)
        return {s: self._tickers[s][1] for s in symbols if s in self._tickers}

    async def all(self) -> list[Ticker]:
        now = self._clock()
        if self._all is not None and now - self._all[0] < ALL_TTL_MS:
            return self._all[1]
        everything = await self._source.fetch_tickers()
        self._all = (now, everything)
        return everything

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

    async def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        if self._candles_source is None:
            return []
        step = TIMEFRAME_MS[timeframe]
        now = self._clock()
        key = (symbol, timeframe)
        cached = self._candles.get(key)
        if cached is None or now - cached[0] >= step:
            end = now - now % step
            start = end - CANDLE_WINDOW * step
            fresh = await self._candles_source.fetch_candles(symbol, timeframe, start, end)
            cached = (now, fresh)
            self._candles[key] = cached
        return cached[1][-limit:]
