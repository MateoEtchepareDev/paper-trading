from collections.abc import Mapping, Sequence
from decimal import Decimal

from papertrading.adapters.outbound.storage.candle_store import fingerprint_candles, runs_of
from papertrading.application.ports import TIMEFRAME_MS, DatasetInfo
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle

HOUR = TIMEFRAME_MS["1h"]
MIN_FEE = FeeSchedule(maker=Decimal("0.001"), taker=Decimal("0.001"))


def candle(t: int, price: float = 100.0, volume: float = 10.0) -> Candle:
    return Candle(t=t, o=price, h=price + 1.0, l=price - 1.0, c=price + 0.5, v=volume)


def series(start: int, count: int, step: int = HOUR, price: float = 100.0) -> list[Candle]:
    return [candle(start + i * step, price + i) for i in range(count)]


class FakeSource:
    exchange = "binance"

    def __init__(self, symbols: Mapping[str, SymbolInfo], now_ms: int) -> None:
        self.symbols_info = dict(symbols)
        self.now_ms = now_ms
        self.series: dict[tuple[str, str], list[Candle]] = {}
        self.missing: set[int] = set()
        self.fetch_calls: list[tuple[str, str, int, int]] = []
        self.symbol_calls = 0

    def add(self, symbol: str, timeframe: str, candles: Sequence[Candle]) -> None:
        self.series[(symbol, timeframe)] = list(candles)

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        self.fetch_calls.append((symbol, timeframe, start, end))
        rows = self.series.get((symbol, timeframe), [])
        return [c for c in rows if start <= c.t < end and c.t not in self.missing]

    async def fetch_symbols(self) -> dict[str, SymbolInfo]:
        self.symbol_calls += 1
        return dict(self.symbols_info)

    async def fetch_fees(self) -> dict[str, FeeSchedule]:
        return {symbol: MIN_FEE for symbol in self.symbols_info}

    async def now(self) -> int:
        return self.now_ms


class MemoryCandleStore:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str, str], dict[int, Candle]] = {}

    def read(
        self, exchange: str, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        rows = self.data.get((exchange, symbol, timeframe), {})
        return [rows[t] for t in sorted(rows) if start <= t < end]

    def write(self, exchange: str, symbol: str, timeframe: str, candles: Sequence[Candle]) -> None:
        rows = self.data.setdefault((exchange, symbol, timeframe), {})
        for c in candles:
            rows[c.t] = c

    def coverage(self, exchange: str, symbol: str, timeframe: str) -> list[tuple[int, int]]:
        rows = self.data.get((exchange, symbol, timeframe), {})
        return runs_of(sorted(rows), TIMEFRAME_MS[timeframe])

    def fingerprint(self, exchange: str, symbol: str, timeframe: str, start: int, end: int) -> str:
        return fingerprint_candles(self.read(exchange, symbol, timeframe, start, end))

    def list(self) -> list[DatasetInfo]:
        return []


class MemorySymbolStore:
    def __init__(self) -> None:
        self.saved: tuple[dict[str, SymbolInfo], dict[str, FeeSchedule], int] | None = None

    def load(
        self, exchange: str
    ) -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule], int] | None:
        return self.saved

    def save(
        self,
        exchange: str,
        symbols: Mapping[str, SymbolInfo],
        fees: Mapping[str, FeeSchedule],
        fetched_at: int,
    ) -> None:
        self.saved = (dict(symbols), dict(fees), fetched_at)


class FakeClock:
    def __init__(self, now_ms: int) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms
