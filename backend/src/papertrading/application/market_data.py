import difflib
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from papertrading.application.ports import (
    TIMEFRAME_MS,
    CandleStore,
    DatasetInfo,
    MarketDataSource,
    SymbolInfoStore,
)
from papertrading.domain.errors import DomainError, ErrorCode, ErrorInfo, shape_error
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle

_BINANCE_UNKNOWN_SYMBOL = -1121
_SUGGESTIONS = 5
_DEFAULT_MAX_AGE_MS = 24 * 3600 * 1000


@dataclass(frozen=True)
class DownloadReport:
    symbol: str
    timeframe: str
    start: int
    end: int
    downloaded: int
    already_stored: int
    gaps: list[tuple[int, int]]
    warnings: list[str]


@dataclass(frozen=True)
class LoadedCandles:
    candles: list[Candle]
    fingerprint: str
    gaps: list[tuple[int, int]]


def find_gaps(times: Sequence[int], timeframe: str, start: int, end: int) -> list[tuple[int, int]]:
    step = TIMEFRAME_MS[timeframe]
    present = set(times)
    gaps: list[tuple[int, int]] = []
    missing_start: int | None = None
    for t in range(start, end, step):
        if t in present:
            if missing_start is not None:
                gaps.append((missing_start, t))
                missing_start = None
        elif missing_start is None:
            missing_start = t
    if missing_start is not None:
        gaps.append((missing_start, end))
    return gaps


def subtract_ranges(
    start: int, end: int, covered: Sequence[tuple[int, int]]
) -> list[tuple[int, int]]:
    holes: list[tuple[int, int]] = []
    cursor = start
    for c_start, c_end in sorted(covered):
        if c_end <= cursor or c_start >= end:
            continue
        if c_start > cursor:
            holes.append((cursor, c_start))
        cursor = max(cursor, c_end)
        if cursor >= end:
            break
    if cursor < end:
        holes.append((cursor, end))
    return holes


def clean_candles(
    candles: Sequence[Candle], timeframe: str, start: int, end: int
) -> tuple[list[Candle], list[str]]:
    step = TIMEFRAME_MS[timeframe]
    kept: list[Candle] = []
    dropped: dict[str, int] = {}
    last_t = start - 1
    for candle in candles:
        reason = _candle_problem(candle, step, start, end, last_t)
        if reason is not None:
            dropped[reason] = dropped.get(reason, 0) + 1
            continue
        kept.append(candle)
        last_t = candle.t
    warnings = [f"{count} candle(s) dropped: {reason}" for reason, count in dropped.items()]
    return kept, warnings


def _candle_problem(candle: Candle, step: int, start: int, end: int, last_t: int) -> str | None:
    if candle.t % step != 0:
        return "time not aligned to timeframe"
    if not start <= candle.t < end:
        return "time outside requested range"
    if candle.t <= last_t:
        return "duplicate or out-of-order time"
    if candle.l > min(candle.o, candle.c):
        return "low above open or close"
    if candle.h < max(candle.o, candle.c):
        return "high below open or close"
    if candle.v < 0:
        return "negative volume"
    return None


def _round_down(value: int, step: int) -> int:
    return value - value % step


class MarketDataService:
    def __init__(
        self,
        source: MarketDataSource,
        candles: CandleStore,
        symbols: SymbolInfoStore,
        clock: Callable[[], int],
        symbol_max_age_ms: int = _DEFAULT_MAX_AGE_MS,
    ) -> None:
        self._source = source
        self._candles = candles
        self._symbols = symbols
        self._clock = clock
        self._max_age_ms = symbol_max_age_ms

    async def symbols(self) -> dict[str, SymbolInfo]:
        return (await self._catalog())[0]

    async def fees(self) -> dict[str, FeeSchedule]:
        return (await self._catalog())[1]

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        known = await self.symbols()
        self._check_symbol(symbol, known)
        return known[symbol]

    async def download(self, symbol: str, timeframe: str, start: int, end: int) -> DownloadReport:
        step = _timeframe_ms(timeframe)
        self._check_symbol(symbol, await self.symbols())
        start = _round_down(start, step)
        end = min(_round_down(end, step), _round_down(await self._source.now(), step))
        exchange = self._source.exchange
        if end <= start:
            return DownloadReport(symbol, timeframe, start, end, 0, 0, [], [])
        already = len(self._candles.read(exchange, symbol, timeframe, start, end))
        warnings: list[str] = []
        downloaded = 0
        holes = subtract_ranges(start, end, self._candles.coverage(exchange, symbol, timeframe))
        for h_start, h_end in holes:
            fetched = await self._source.fetch_candles(symbol, timeframe, h_start, h_end)
            good, problems = clean_candles(fetched, timeframe, h_start, h_end)
            warnings.extend(problems)
            if good:
                self._candles.write(exchange, symbol, timeframe, good)
                downloaded += len(good)
        stored = self._candles.read(exchange, symbol, timeframe, start, end)
        gaps = find_gaps([c.t for c in stored], timeframe, start, end)
        return DownloadReport(
            symbol=symbol,
            timeframe=timeframe,
            start=start,
            end=end,
            downloaded=downloaded,
            already_stored=already,
            gaps=gaps,
            warnings=warnings,
        )

    def load(self, symbol: str, timeframe: str, start: int, end: int) -> LoadedCandles:
        step = _timeframe_ms(timeframe)
        start = _round_down(start, step)
        end = _round_down(end, step)
        exchange = self._source.exchange
        candles = self._candles.read(exchange, symbol, timeframe, start, end)
        return LoadedCandles(
            candles=candles,
            fingerprint=self._candles.fingerprint(exchange, symbol, timeframe, start, end),
            gaps=find_gaps([c.t for c in candles], timeframe, start, end),
        )

    def read_stored(self, symbol: str, timeframe: str, start: int, end: int) -> list[Candle]:
        """Stored candles in [start, end) with no download, for the charts."""
        return self._candles.read(self._source.exchange, symbol, timeframe, start, end)

    def list(self) -> list[DatasetInfo]:
        return self._candles.list()

    @property
    def exchange(self) -> str:
        return self._source.exchange

    def stored_range(self, symbol: str, timeframe: str) -> tuple[int, int] | None:
        """Open times of the first and the last stored candle, or None when nothing is stored."""
        spans = self._candles.coverage(self._source.exchange, symbol, timeframe)
        if not spans:
            return None
        return spans[0][0], spans[-1][1] - _timeframe_ms(timeframe)

    async def _catalog(self) -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule]]:
        exchange = self._source.exchange
        cached = self._symbols.load(exchange)
        now = self._clock()
        if cached is not None and now - cached[2] < self._max_age_ms:
            return cached[0], cached[1]
        symbols = await self._source.fetch_symbols()
        fees = await self._source.fetch_fees()
        self._symbols.save(exchange, symbols, fees, now)
        return symbols, fees

    def _check_symbol(self, symbol: str, known: dict[str, SymbolInfo]) -> None:
        if symbol in known:
            return
        close = difflib.get_close_matches(symbol, list(known), n=_SUGGESTIONS, cutoff=0.5)
        hint = (
            f"{symbol} is not a known symbol; did you mean {', '.join(close)}?"
            if close
            else f"{symbol} is not a known symbol; check the spelling, e.g. BTCUSDT"
        )
        raise DomainError(
            ErrorInfo(
                code=ErrorCode.UNKNOWN_SYMBOL,
                message="Invalid symbol.",
                hint=hint,
                location="symbol",
                binance_code=_BINANCE_UNKNOWN_SYMBOL,
            )
        )


def _timeframe_ms(timeframe: str) -> int:
    if timeframe not in TIMEFRAME_MS:
        raise shape_error("timeframe", f"timeframe must be one of {', '.join(TIMEFRAME_MS)}")
    return TIMEFRAME_MS[timeframe]
