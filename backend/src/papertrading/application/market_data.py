from __future__ import annotations

import difflib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from papertrading.application.ports import (
    TIMEFRAME_MS,
    CandleStore,
    DatasetInfo,
    FetchedRangeStore,
    MarketDataSource,
    SymbolInfoStore,
)
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.errors import DomainError, ErrorCode, ErrorInfo, shape_error
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.market.calendar import (
    has_session_time,
    is_session_time,
    session_gaps,
)
from papertrading.domain.market.stocks import (
    FEE_STOCK_ZERO,
    seed_symbols,
    stock_fee,
    stock_symbol,
    valid_ticker,
)
from papertrading.domain.models import Candle

_BINANCE_UNKNOWN_SYMBOL = -1121
_SUGGESTIONS = 5
_DEFAULT_MAX_AGE_MS = 24 * 3600 * 1000
_STOCK_CLASSES = ("stock", "etf", "index")


SETTLE_STEPS = 2  # crypto: the last two candles may still change at the exchange
EQUITY_SETTLE_MS = 24 * 60 * 60 * 1000  # Yahoo intraday data can arrive hours late


class CandleSource(Protocol):
    """What the service needs from a venue: its name, its clock and its candles."""

    exchange: str

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]: ...

    async def now(self) -> int: ...


class FuturesDataSource(Protocol):
    """F25: the mark price candles and the funding rates of a USDⓈ-M venue."""

    exchange: str

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]: ...

    async def fetch_funding_rates(
        self, symbol: str, start: int, end: int
    ) -> list[FundingPoint]: ...

    async def now(self) -> int: ...


FUNDING_MAX_INTERVAL_MS = 8 * 3_600_000  # Binance funding is every 8 h at most
FUNDING_BUCKET = "1h"  # funding points are stored under this timeframe (their times are on it)


def _mark_label(source: FuturesDataSource) -> str:
    return f"{source.exchange}-mark"


def _funding_label(source: FuturesDataSource) -> str:
    return f"{source.exchange}-funding"


def _funding_candle(point: FundingPoint) -> Candle:
    rate = float(point.rate)
    return Candle(t=point.time, o=rate, h=rate, l=rate, c=rate, v=0.0)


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


def gaps_for(
    times: Sequence[int], timeframe: str, start: int, end: int, equity: bool
) -> list[tuple[int, int]]:
    """Gaps of a market: every step for crypto, missing session candles for equities."""
    if not equity:
        return find_gaps(times, timeframe, start, end)
    return session_gaps(times, timeframe, start, end, TIMEFRAME_MS[timeframe])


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
    candles: Sequence[Candle], timeframe: str, start: int, end: int, equity: bool = False
) -> tuple[list[Candle], list[str]]:
    step = TIMEFRAME_MS[timeframe]
    kept: list[Candle] = []
    dropped: dict[str, int] = {}
    last_t = start - 1
    for candle in candles:
        reason = _candle_problem(candle, (step, timeframe, equity), start, end, last_t)
        if reason is not None:
            dropped[reason] = dropped.get(reason, 0) + 1
            continue
        kept.append(candle)
        last_t = candle.t
    warnings = [f"{count} candle(s) dropped: {reason}" for reason, count in dropped.items()]
    return kept, warnings


def _candle_problem(
    candle: Candle, bar: tuple[int, str, bool], start: int, end: int, last_t: int
) -> str | None:
    step, timeframe, equity = bar
    aligned = is_session_time(candle.t, timeframe) if equity else candle.t % step == 0
    if not aligned:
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
    """Candles, symbols and fees of every venue: Binance (crypto, the default) and Yahoo
    (stocks, ETFs and indexes, read-only for live trading). A symbol's venue decides its source."""

    def __init__(
        self,
        source: MarketDataSource,
        candles: CandleStore,
        symbols: SymbolInfoStore,
        clock: Callable[[], int],
        symbol_max_age_ms: int = _DEFAULT_MAX_AGE_MS,
        yahoo: CandleSource | None = None,
        fetched: FetchedRangeStore | None = None,
        futures: FuturesDataSource | None = None,
    ) -> None:
        self._source = source
        self._candles = candles
        self._symbols = symbols
        self._clock = clock
        self._max_age_ms = symbol_max_age_ms
        self._yahoo = yahoo
        self._fetched = fetched
        self._futures = futures

    async def symbols(self) -> dict[str, SymbolInfo]:
        return {**(await self._catalog())[0], **self._yahoo_registry()[0]}

    async def fees(self) -> dict[str, FeeSchedule]:
        return {**(await self._catalog())[1], **self._yahoo_registry()[1]}

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        known = await self.symbols()
        self._check_symbol(symbol, known)
        return known[symbol]

    async def download(self, symbol: str, timeframe: str, start: int, end: int) -> DownloadReport:
        source = self._route(symbol)
        equity = self._is_equity(source)
        step = _timeframe_ms(timeframe)
        self._check_symbol(symbol, await self.symbols())
        start = _round_down(start, step)
        end = min(_round_down(end, step), _round_down(await source.now(), step))
        exchange = source.exchange
        if end <= start:
            return DownloadReport(symbol, timeframe, start, end, 0, 0, [], [])
        already = len(self._candles.read(exchange, symbol, timeframe, start, end))
        warnings: list[str] = []
        downloaded = 0
        covered = self._candles.coverage(exchange, symbol, timeframe)
        if self._fetched is not None:
            covered += self._fetched.fetched(exchange, symbol, timeframe)
        holes = subtract_ranges(start, end, covered)
        if equity:
            # Nights and weekends hold no session candle, so they are never fetched.
            holes = [hole for hole in holes if has_session_time(hole[0], hole[1], timeframe)]
        # Recent data may still arrive late (Yahoo is delayed), so only ranges older than the
        # settle window are remembered as fetched; newer holes are fetched again next time.
        settled = _round_down(await source.now(), step) - (
            EQUITY_SETTLE_MS if equity else SETTLE_STEPS * step
        )
        for h_start, h_end in holes:
            fetched = await source.fetch_candles(symbol, timeframe, h_start, h_end)
            good, problems = clean_candles(fetched, timeframe, h_start, h_end, equity)
            warnings.extend(problems)
            if good:
                self._candles.write(exchange, symbol, timeframe, good)
                downloaded += len(good)
            mark_end = min(h_end, settled)
            if self._fetched is not None and mark_end > h_start:
                self._fetched.mark_fetched(exchange, symbol, timeframe, h_start, mark_end)
        stored = self._candles.read(exchange, symbol, timeframe, start, end)
        gaps = gaps_for([c.t for c in stored], timeframe, start, end, equity)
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
        source = self._route(symbol)
        equity = self._is_equity(source)
        step = _timeframe_ms(timeframe)
        start = _round_down(start, step)
        end = _round_down(end, step)
        exchange = source.exchange
        candles = self._candles.read(exchange, symbol, timeframe, start, end)
        fingerprint = self._candles.fingerprint(exchange, symbol, timeframe, start, end)
        return LoadedCandles(
            candles=candles,
            fingerprint=f"adjusted:{fingerprint}" if equity else fingerprint,
            gaps=gaps_for([c.t for c in candles], timeframe, start, end, equity),
        )

    def read_stored(self, symbol: str, timeframe: str, start: int, end: int) -> list[Candle]:
        """Stored candles in [start, end) with no download, for the charts."""
        return self._candles.read(self._route(symbol).exchange, symbol, timeframe, start, end)

    def list(self) -> list[DatasetInfo]:
        return self._candles.list()

    def _futures_source(self) -> FuturesDataSource:
        if self._futures is None:
            raise DomainError(
                ErrorInfo(
                    code="futures_unavailable",
                    message="No USDⓈ-M futures data source is configured.",
                    hint="futures data needs Binance public data or PT_FAKE_MARKET=1",
                )
            )
        return self._futures

    async def download_mark(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> DownloadReport:
        """Mark price candles of a futures symbol, stored like candles under <venue>-mark."""
        source = self._futures_source()
        step = _timeframe_ms(timeframe)
        start = _round_down(start, step)
        end = min(_round_down(end, step), _round_down(await source.now(), step))
        label = _mark_label(source)
        if end <= start:
            return DownloadReport(symbol, timeframe, start, end, 0, 0, [], [])
        already = len(self._candles.read(label, symbol, timeframe, start, end))
        holes = subtract_ranges(start, end, self._candles.coverage(label, symbol, timeframe))
        warnings: list[str] = []
        downloaded = 0
        for h_start, h_end in holes:
            fetched = await source.fetch_mark_candles(symbol, timeframe, h_start, h_end)
            good, problems = clean_candles(fetched, timeframe, h_start, h_end)
            warnings.extend(problems)
            if good:
                self._candles.write(label, symbol, timeframe, good)
                downloaded += len(good)
        stored = self._candles.read(label, symbol, timeframe, start, end)
        gaps = gaps_for([c.t for c in stored], timeframe, start, end, False)
        return DownloadReport(symbol, timeframe, start, end, downloaded, already, gaps, warnings)

    def load_mark(self, symbol: str, timeframe: str, start: int, end: int) -> LoadedCandles:
        label = _mark_label(self._futures_source())
        step = _timeframe_ms(timeframe)
        start = _round_down(start, step)
        end = _round_down(end, step)
        candles = self._candles.read(label, symbol, timeframe, start, end)
        return LoadedCandles(
            candles=candles,
            fingerprint=self._candles.fingerprint(label, symbol, timeframe, start, end),
            gaps=gaps_for([c.t for c in candles], timeframe, start, end, False),
        )

    async def download_funding(self, symbol: str, start: int, end: int) -> DownloadReport:
        """Historical funding rates, stored one point per funding time (o=h=l=c=rate)."""
        source = self._futures_source()
        end = min(end, await source.now())
        label = _funding_label(source)
        if end <= start:
            return DownloadReport(symbol, FUNDING_BUCKET, start, end, 0, 0, [], [])
        already = len(self._candles.read(label, symbol, FUNDING_BUCKET, start, end))
        # Funding points are hours apart, so the stored hourly runs are single points with gaps
        # between them. Read the store as one span from the first point to the last (plus the
        # longest funding interval); otherwise every gap is a "hole" fetched again on each call.
        spans = self._candles.coverage(label, symbol, FUNDING_BUCKET)
        covered = [(spans[0][0], spans[-1][1] + FUNDING_MAX_INTERVAL_MS)] if spans else []
        holes = subtract_ranges(start, end, covered)
        downloaded = 0
        for h_start, h_end in holes:
            points = await source.fetch_funding_rates(symbol, h_start, h_end)
            if points:
                self._candles.write(
                    label, symbol, FUNDING_BUCKET, [_funding_candle(p) for p in points]
                )
                downloaded += len(points)
        return DownloadReport(symbol, FUNDING_BUCKET, start, end, downloaded, already, [], [])

    def load_funding(self, symbol: str, start: int, end: int) -> tuple[list[FundingPoint], str]:
        """Stored funding points in [start, end) and their fingerprint."""
        label = _funding_label(self._futures_source())
        candles = self._candles.read(label, symbol, FUNDING_BUCKET, start, end)
        points = [FundingPoint(c.t, Decimal(str(c.c))) for c in candles]
        return points, self._candles.fingerprint(label, symbol, FUNDING_BUCKET, start, end)

    @property
    def exchange(self) -> str:
        return self._source.exchange

    def stored_range(self, symbol: str, timeframe: str) -> tuple[int, int] | None:
        """Open times of the first and the last stored candle, or None when nothing is stored."""
        spans = self._candles.coverage(self._route(symbol).exchange, symbol, timeframe)
        if not spans:
            return None
        return spans[0][0], spans[-1][1] - _timeframe_ms(timeframe)

    async def add_yahoo_symbol(self, ticker: str, asset_class: str) -> SymbolInfo:
        """Add a Yahoo ticker (stock, ETF or index) to the registry. Indexes are read-only."""
        if self._yahoo is None:
            raise DomainError(
                ErrorInfo(
                    code="invalid_request",
                    message="Invalid 'venue'.",
                    hint="Yahoo data is not configured on this server",
                    location="venue",
                )
            )
        if not valid_ticker(ticker):
            raise DomainError(
                ErrorInfo(
                    code="invalid_request",
                    message="Invalid 'symbol'.",
                    hint="use a Yahoo ticker such as SPY, AAPL or ^GSPC",
                    location="symbol",
                )
            )
        if asset_class not in _STOCK_CLASSES:
            raise DomainError(
                ErrorInfo(
                    code="invalid_request",
                    message="Invalid 'asset_class'.",
                    hint="asset_class must be one of stock, etf, index",
                    location="asset_class",
                )
            )
        if ticker in await self.symbols():
            raise DomainError(
                ErrorInfo(
                    code="invalid_request",
                    message="Invalid 'symbol'.",
                    hint=f"{ticker} is already a symbol",
                    location="symbol",
                )
            )
        info = stock_symbol(ticker, asset_class)
        symbols, fees = self._yahoo_registry()
        symbols = {**symbols, ticker: info}
        fees = {**fees, ticker: stock_fee(FEE_STOCK_ZERO)}
        self._symbols.save(self._yahoo.exchange, symbols, fees, self._clock())
        return info

    def exchange_of(self, symbol: str) -> str:
        """The venue that stores a symbol's candles (binance or yahoo)."""
        return self._route(symbol).exchange

    async def list_symbols(self, asset_class: str | None = None) -> Sequence[SymbolInfo]:
        """Every symbol of every venue, by symbol, optionally of one asset class."""
        infos = (await self.symbols()).values()
        return sorted(
            (info for info in infos if asset_class is None or info.asset_class == asset_class),
            key=lambda info: info.symbol,
        )

    def _route(self, symbol: str) -> CandleSource:
        if self._yahoo is not None and symbol in self._yahoo_registry()[0]:
            return self._yahoo
        return self._source

    def _is_equity(self, source: CandleSource) -> bool:
        return self._yahoo is not None and source is self._yahoo

    def _yahoo_registry(self) -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule]]:
        if self._yahoo is None:
            return {}, {}
        loaded = self._symbols.load(self._yahoo.exchange)
        if loaded is None:
            seeds = seed_symbols()
            return seeds, {symbol: stock_fee(FEE_STOCK_ZERO) for symbol in seeds}
        return dict(loaded[0]), dict(loaded[1])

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

    def _check_symbol(self, symbol: str, known: Mapping[str, SymbolInfo]) -> None:
        if symbol in known:
            return
        close = difflib.get_close_matches(symbol, list(known), n=_SUGGESTIONS, cutoff=0.5)
        hint = (
            f"{symbol} is not a known symbol; did you mean {', '.join(close)}?"
            if close
            else f"{symbol} is not a known symbol; check the spelling, e.g. BTCUSDT or SPY"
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
