"""F24 test rig: recorded Yahoo frames from tests/fixtures/yahoo, a recording downloader (no
network), a buy-once sandbox and the market service wired to the Yahoo source."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from application.fakes import FakeClock, FakeSource, MemoryCandleStore
from papertrading.adapters.outbound.market_data.yfinance_source import YahooSource
from papertrading.adapters.outbound.storage.fetched_ranges import merge_ranges
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import SandboxSession
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.market.calendar import NEW_YORK
from papertrading.domain.market.stocks import seed_symbols
from papertrading.domain.models import Candle

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "yahoo"
DAY_MS = 86_400_000
NOW = int(datetime(2026, 12, 8, 12, 0, tzinfo=UTC).timestamp() * 1000)


def ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0, zone: str = "UTC") -> int:
    tz = NEW_YORK if zone == "NY" else UTC
    return int(datetime(year, month, day, hour, minute, tzinfo=tz).timestamp() * 1000)


def load_frame(name: str) -> pd.DataFrame:
    """A recorded frame as yfinance returns it: daily frames by date, intraday by NY stamp."""
    path = FIXTURES / name
    if name.endswith("_1d.csv"):
        frame = pd.read_csv(path, index_col="Date", parse_dates=True)
        return frame
    frame = pd.read_csv(path, index_col="Datetime")
    frame.index = pd.to_datetime(frame.index, utc=True).tz_convert(NEW_YORK)
    return frame


class RecordingDownloader:
    """Replaces yfinance: returns the recorded frame for each ticker and interval, and records
    every call so tests can assert what was fetched."""

    def __init__(self, frames: Mapping[tuple[str, str], pd.DataFrame]) -> None:
        self._frames = dict(frames)
        self.calls: list[tuple[str, str, int, int]] = []

    def __call__(self, ticker: str, interval: str, start: int, end: int) -> pd.DataFrame:
        self.calls.append((ticker, interval, start, end))
        return self._frames.get((ticker, interval), pd.DataFrame())


def standard_frames() -> dict[tuple[str, str], pd.DataFrame]:
    return {
        ("SPY", "1d"): load_frame("spy_1d.csv"),
        ("SPY", "1h"): load_frame("spy_1h.csv"),
        ("AAPL", "1d"): load_frame("aapl_1d.csv"),
    }


class MemoryFetchedRanges:
    """The fetched ranges of a test, kept in a dict (the SQLite store is tested on its own)."""

    def __init__(self) -> None:
        self.spans: dict[tuple[str, str, str], list[tuple[int, int]]] = {}

    def fetched(self, venue: str, symbol: str, timeframe: str) -> list[tuple[int, int]]:
        return list(self.spans.get((venue, symbol, timeframe), []))

    def mark_fetched(self, venue: str, symbol: str, timeframe: str, start: int, end: int) -> None:
        key = (venue, symbol, timeframe)
        self.spans[key] = merge_ranges([*self.spans.get(key, []), (start, end)])


def build_market(
    downloader: RecordingDownloader,
    *,
    now: int = NOW,
    fee: FeeSchedule | None = None,
) -> MarketDataService:
    """The service with a Yahoo source on the fake downloader and a Binance source with BTCUSDT."""
    from domain.fixtures import BTCUSDT

    binance = FakeSource({"BTCUSDT": BTCUSDT}, now)
    symbols = KeyedSymbolStore()
    if fee is not None:
        seeded = seed_symbols()
        fees = {symbol: fee for symbol in seeded}
        symbols.save("yahoo", seeded, fees, now)
    yahoo = YahooSource(downloader=downloader, clock=lambda: now)
    return MarketDataService(
        binance,
        MemoryCandleStore(),
        symbols,
        clock=FakeClock(now),
        yahoo=yahoo,
        fetched=MemoryFetchedRanges(),
    )


def spy() -> SymbolInfo:
    return seed_symbols()["SPY"]


class BuyTenSession:
    """A strategy session that buys ten shares when flat and holds them (buy and hold)."""

    def __init__(self) -> None:
        self.params: Mapping[str, object] = {}
        self.warmup = 0
        self.closed = False

    async def step(self, candle: Candle, view: Any) -> tuple[list[dict[str, object]], list[str]]:
        if view.base_total == 0:
            return [{"side": "BUY", "type": "MARKET", "quantity": "10"}], []
        return [], []

    async def close(self) -> None:
        self.closed = True


class FakeSandbox:
    """Opens a BuyTenSession for every run, in place of the Docker sandbox."""

    def __init__(self, strategy: Any = None) -> None:
        self._strategy = strategy

    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: SymbolInfo,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> SandboxSession:
        return BuyTenSession()


def buy_ten(candle: Candle, view: Any) -> list[dict[str, object]]:
    return [{"side": "BUY", "type": "MARKET", "quantity": "10"}] if view.base_total == 0 else []


class KeyedSymbolStore:
    """A symbol store with one slot per exchange, as the real JSON store has."""

    def __init__(self) -> None:
        self.data: dict[str, tuple[dict[str, SymbolInfo], dict[str, FeeSchedule], int]] = {}

    def load(
        self, exchange: str
    ) -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule], int] | None:
        return self.data.get(exchange)

    def save(
        self,
        exchange: str,
        symbols: Mapping[str, SymbolInfo],
        fees: Mapping[str, FeeSchedule],
        fetched_at: int,
    ) -> None:
        self.data[exchange] = (dict(symbols), dict(fees), fetched_at)
