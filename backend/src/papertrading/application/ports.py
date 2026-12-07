from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle

TIMEFRAME_MS: dict[str, int] = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


@dataclass(frozen=True, slots=True)
class DatasetInfo:
    exchange: str
    symbol: str
    timeframe: str
    start: int
    end: int
    candles: int
    gaps: int


class MarketDataSource(Protocol):
    exchange: str

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]: ...

    async def fetch_symbols(self) -> dict[str, SymbolInfo]: ...

    async def fetch_fees(self) -> dict[str, FeeSchedule]: ...

    async def now(self) -> int: ...


class CandleStore(Protocol):
    def read(
        self, exchange: str, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]: ...

    def write(
        self, exchange: str, symbol: str, timeframe: str, candles: Sequence[Candle]
    ) -> None: ...

    def coverage(self, exchange: str, symbol: str, timeframe: str) -> list[tuple[int, int]]: ...

    def fingerprint(
        self, exchange: str, symbol: str, timeframe: str, start: int, end: int
    ) -> str: ...

    def list(self) -> list[DatasetInfo]: ...


class SymbolInfoStore(Protocol):
    def load(
        self, exchange: str
    ) -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule], int] | None: ...

    def save(
        self,
        exchange: str,
        symbols: Mapping[str, SymbolInfo],
        fees: Mapping[str, FeeSchedule],
        fetched_at: int,
    ) -> None: ...


class SandboxSession(Protocol):
    """One open strategy session. `warmup` is how many more candles the strategy still needs."""

    params: Mapping[str, object]
    warmup: int

    async def step(
        self, candle: Candle, view: PortfolioView
    ) -> tuple[list[dict[str, object]], list[str]]: ...

    async def close(self) -> None: ...


class SandboxPort(Protocol):
    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: SymbolInfo,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> SandboxSession: ...
