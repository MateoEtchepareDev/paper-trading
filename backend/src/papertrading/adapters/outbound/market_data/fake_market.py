"""A test-only market with no internet: deterministic prices, symbols, fees, tickers, trades,
candles and a book stream. The app uses it only when PT_FAKE_MARKET=1 (the web e2e run).

Prices follow a slow sine wave around a base price, so resting limits near the mid price fill
within seconds of a run, and every call with the same clock reading returns the same data.
"""

import asyncio
import math
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from papertrading.application.ports import (
    MarkUpdate,
    StreamEvent,
    StreamState,
    StreamStatus,
    Ticker,
)
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.errors import unknown_symbol_error
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import (
    LotSizeFilter,
    NotionalFilter,
    PriceFilter,
    SymbolInfo,
)
from papertrading.domain.models import FUTURES_ONLY_TYPES, Candle, OrderType, Side

_D = Decimal
PERIOD_MS = 30_000
AMPLITUDE = 0.01
LEVELS = 20
TIMEFRAME_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}

# symbol -> (base asset, quote asset, base price, tick size, step size)
MARKETS: dict[str, tuple[str, str, _D, _D, _D]] = {
    "BTCUSDT": ("BTC", "USDT", _D("60000"), _D("0.01"), _D("0.00001")),
    "ETHUSDT": ("ETH", "USDT", _D("3000"), _D("0.01"), _D("0.0001")),
    "BNBUSDT": ("BNB", "USDT", _D("600"), _D("0.01"), _D("0.001")),
    "BTCFDUSD": ("BTC", "FDUSD", _D("60000"), _D("0.01"), _D("0.00001")),
    "ETHBTC": ("ETH", "BTC", _D("0.05"), _D("0.000001"), _D("0.0001")),
}


def _info(symbol: str) -> SymbolInfo:
    base, quote, _, tick, step = MARKETS[symbol]
    return SymbolInfo(
        symbol=symbol,
        base_asset=base,
        quote_asset=quote,
        status="TRADING",
        base_precision=8,
        quote_precision=8,
        order_types=frozenset(OrderType) - FUTURES_ONLY_TYPES,
        oco_allowed=True,
        oto_allowed=True,
        price_filter=PriceFilter(tick, _D("1000000"), tick),
        lot_size=LotSizeFilter(step, _D("9000"), step),
        market_lot_size=LotSizeFilter(_D("0"), _D("9000"), _D("0")),
        notional=NotionalFilter(_D("5"), True, _D("9000000"), False, 5),
    )


def price_at(symbol: str, now: int) -> _D:
    _, _, base, tick, _ = MARKETS[symbol]
    wave = 1 + AMPLITUDE * math.sin(2 * math.pi * now / PERIOD_MS)
    return _quantize(base * _D(repr(wave)), tick)


def _quantize(value: _D, tick: _D) -> _D:
    return (value / tick).to_integral_value() * tick


def _check(symbol: str) -> None:
    if symbol not in MARKETS:
        raise unknown_symbol_error(symbol)


class FakeStream:
    """A MarketStream that publishes a 20-level book and two trades per symbol every 0.3 s."""

    def __init__(self, clock: Callable[[], int]) -> None:
        self._clock = clock
        self._symbols: list[str] = []
        self._announced: set[str] = set()
        self._closed = False

    async def subscribe(self, symbol: str) -> None:
        if symbol not in self._symbols:
            self._symbols.append(symbol)

    async def unsubscribe(self, symbol: str) -> None:
        if symbol in self._symbols:
            self._symbols.remove(symbol)

    async def events(self) -> AsyncIterator[StreamEvent]:
        while not self._closed:
            now = self._clock()
            for symbol in list(self._symbols):
                if symbol not in self._announced:
                    self._announced.add(symbol)
                    yield StreamStatus(symbol, StreamState.LIVE, now)
                yield _book(symbol, now)
                for taker in (Side.BUY, Side.SELL):
                    yield _trade(symbol, now, taker)
            await asyncio.sleep(0.3)

    async def close(self) -> None:
        self._closed = True


def _book(symbol: str, now: int) -> OrderBook:
    tick = MARKETS[symbol][3]
    mid = price_at(symbol, now)
    gap = max(tick, _quantize(mid * _D("0.0001"), tick))
    bids = tuple(
        (_quantize(mid - gap * (i + 1), tick), _D("0.5") + _D(i) / 10) for i in range(LEVELS)
    )
    asks = tuple(
        (_quantize(mid + gap * (i + 1), tick), _D("0.5") + _D(i) / 10) for i in range(LEVELS)
    )
    return OrderBook(symbol, now, bids, asks)


def _trade(symbol: str, now: int, taker: Side) -> PublicTrade:
    return PublicTrade(
        symbol, now, price_at(symbol, now), _D("0.25"), taker, f"{symbol}-{now}-{taker}"
    )


class FakeMarket:
    """Implements the market data, ticker and stream ports for the e2e run."""

    exchange = "binance"

    def __init__(self, clock: Callable[[], int]) -> None:
        self._clock = clock

    async def now(self) -> int:
        return self._clock()

    async def fetch_symbols(self) -> dict[str, SymbolInfo]:
        return {symbol: _info(symbol) for symbol in MARKETS}

    async def fetch_fees(self) -> dict[str, FeeSchedule]:
        return {symbol: FeeSchedule() for symbol in MARKETS}

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        _check(symbol)
        step = TIMEFRAME_MS[timeframe]
        out: list[Candle] = []
        opened = start - start % step
        while opened < end:
            p = float(price_at(symbol, opened))
            out.append(Candle(t=opened, o=p, h=p * 1.001, l=p * 0.999, c=p, v=12.5))
            opened += step
        return out

    async def fetch_ticker(self, symbol: str) -> Ticker:
        _check(symbol)
        return self._ticker(symbol)

    async def fetch_tickers(self) -> list[Ticker]:
        return [self._ticker(symbol) for symbol in MARKETS]

    async def fetch_tickers_for(self, symbols: list[str]) -> list[Ticker]:
        for symbol in symbols:
            _check(symbol)
        return [self._ticker(symbol) for symbol in symbols]

    async def fetch_trades(self, symbol: str, limit: int) -> list[PublicTrade]:
        _check(symbol)
        now = self._clock()
        return [
            PublicTrade(
                symbol,
                now - i * 1000,
                price_at(symbol, now - i * 1000),
                _D("0.2"),
                Side.BUY if i % 2 == 0 else Side.SELL,
                f"{symbol}-h{i}",
            )
            for i in range(limit)
        ]

    def stream(self) -> FakeStream:
        return FakeStream(self._clock)

    def _ticker(self, symbol: str) -> Ticker:
        base = MARKETS[symbol][2]
        now = self._clock()
        return Ticker(
            symbol=symbol,
            last=price_at(symbol, now),
            change_pct=_D("1.25"),
            high=_quantize(base * _D("1.02"), MARKETS[symbol][3]),
            low=_quantize(base * _D("0.98"), MARKETS[symbol][3]),
            quote_volume=_D("1234567.89"),
        )


def fake_yahoo_downloader(ticker: str, interval: str, start: int, end: int) -> Any:
    """An offline stand-in for the yfinance download (PT_FAKE_MARKET): deterministic bars on
    weekdays, at the session open for daily and in the New York session for intraday, so tests
    and the e2e run never reach Yahoo."""
    import pandas as pd

    from papertrading.domain.market.calendar import NEW_YORK, session_opens

    days = pd.date_range(
        pd.Timestamp(start, unit="ms", tz="UTC").date(),
        pd.Timestamp(end - 1, unit="ms", tz="UTC").date(),
        freq="B",
    )
    seed = sum(ord(ch) for ch in ticker)
    rows: list[dict[str, float]] = []
    stamps: list[Any] = []
    for index, day in enumerate(days):
        base = 100.0 + seed % 50 + index * 0.5
        if interval == "1d":
            stamps.append(pd.Timestamp(day.date()))
            rows.append(_bar(base, index))
            continue
        for ms_open in session_opens(day.date(), interval):
            stamps.append(pd.Timestamp(ms_open, unit="ms", tz="UTC").tz_convert(NEW_YORK))
            rows.append(_bar(base, index))
    frame = pd.DataFrame(rows, index=pd.DatetimeIndex(stamps))
    return frame[["Open", "High", "Low", "Close", "Volume"]]


def _bar(base: float, index: int) -> dict[str, float]:
    close = base + (index % 5) * 0.4
    return {
        "Open": base,
        "High": max(base, close) + 1.0,
        "Low": min(base, close) - 1.0,
        "Close": close,
        "Volume": 1_000_000.0 + index * 1000.0,
    }


FUNDING_EVERY_MS = 8 * 3_600_000
FAKE_FUNDING_RATE = Decimal("0.0001")


class FakeFutures:
    """F25 offline USDⓈ-M data: mark candles and funding points. With no scripted data, the mark
    price equals the offline trade candles and funding is 0.01% every 8 hours. Tests script both."""

    exchange = "binanceusdm"

    def __init__(
        self,
        clock: Callable[[], int],
        marks: Mapping[str, Sequence[Candle]] | None = None,
        funding: Mapping[str, Sequence[FundingPoint]] | None = None,
    ) -> None:
        self._clock = clock
        self._marks = marks
        self._funding = funding
        self._trades = FakeMarket(clock)

    async def now(self) -> int:
        return self._clock()

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        if self._marks is None:
            return await self._trades.fetch_candles(symbol, timeframe, start, end)
        return [c for c in self._marks.get(symbol, ()) if start <= c.t < end]

    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[FundingPoint]:
        if self._funding is None:
            first = -(-start // FUNDING_EVERY_MS) * FUNDING_EVERY_MS
            return [FundingPoint(t, FAKE_FUNDING_RATE) for t in range(first, end, FUNDING_EVERY_MS)]
        return [p for p in self._funding.get(symbol, ()) if start <= p.time < end]


class FakeMarkStream:
    """F25 offline live mark stream: the scripted updates in order, then the stream ends."""

    def __init__(self, script: Sequence[MarkUpdate]) -> None:
        self._script = list(script)
        self.subscribed: list[str] = []

    async def subscribe(self, symbol: str) -> None:
        self.subscribed.append(symbol)

    async def unsubscribe(self, symbol: str) -> None:
        self.subscribed = [s for s in self.subscribed if s != symbol]

    async def updates(self) -> AsyncIterator[MarkUpdate]:
        for update in self._script:
            yield update

    async def close(self) -> None:
        return None


FAKE_FUNDING_RATE = _D("0.0001")


class LiveFakeMarkStream:
    """F25 offline live mark stream for the app's offline market (PT_FAKE_MARKET): every second,
    each subscribed symbol's mark is its offline price (`price_at`), with a 0.01% funding rate."""

    def __init__(self, clock: Callable[[], int], interval_s: float = 1.0) -> None:
        self._clock = clock
        self._interval_s = interval_s
        self._symbols: list[str] = []
        self._closed = False

    async def subscribe(self, symbol: str) -> None:
        if symbol in MARKETS and symbol not in self._symbols:
            self._symbols.append(symbol)

    async def unsubscribe(self, symbol: str) -> None:
        if symbol in self._symbols:
            self._symbols.remove(symbol)

    async def updates(self) -> AsyncIterator[MarkUpdate]:
        while not self._closed:
            now = self._clock()
            for symbol in list(self._symbols):
                yield MarkUpdate(symbol, price_at(symbol, now), FAKE_FUNDING_RATE, now)
            await asyncio.sleep(self._interval_s)

    async def close(self) -> None:
        self._closed = True
