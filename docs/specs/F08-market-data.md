# F08 Market data: CCXT source and Parquet store

Status: **done** (2026-12-07). Requirements: R1, R17. Depends on F03 (models, SymbolInfo).

## Goal

Download historical candles and Binance's real symbol rules (filters, fees) from public endpoints, store them locally, and serve them to backtests with a fingerprint so runs can be repeated (R6). The application use case behind U2 (`list_data`, `download_data`).

## Scope

In: the ports, the CCXT adapter for Binance spot (candles and market info), the Parquet candle store, the symbol-info cache, gap detection and data checks, the `market_data` use case.
Out: live websockets (F14), futures data (F25), yfinance (F24), the MCP and REST layers (F10, F13).

## Files

```
backend/pyproject.toml                                  # add ccxt, pandas, pyarrow
backend/src/papertrading/application/ports.py           # MarketDataSource, CandleStore, SymbolInfoStore
backend/src/papertrading/application/market_data.py     # MarketDataService (U2)
backend/src/papertrading/adapters/outbound/market_data/__init__.py
backend/src/papertrading/adapters/outbound/market_data/ccxt_source.py
backend/src/papertrading/adapters/outbound/market_data/binance_rules.py   # raw Binance JSON -> SymbolInfo, FeeSchedule
backend/src/papertrading/adapters/outbound/storage/__init__.py
backend/src/papertrading/adapters/outbound/storage/candle_store.py
backend/src/papertrading/adapters/outbound/storage/symbol_store.py
backend/tests/application/__init__.py
backend/tests/application/fakes.py                      # in-memory fakes of the ports
backend/tests/application/test_market_data.py
backend/tests/adapters/test_binance_rules.py
backend/tests/adapters/test_candle_store.py
backend/tests/adapters/fixtures/binance_exchange_info_sample.json   # BTCUSDT, ETHBTC, BNBUSDT from the public endpoint
backend/tests/network/test_ccxt_binance.py              # marked network
```

## Interfaces

**Timeframes:** `1m, 5m, 15m, 1h, 4h, 1d` (milliseconds via a table). Candle times are open times in ms UTC.

**Ports** (`application/ports.py`, `Protocol` classes, async where I/O):

```python
class MarketDataSource(Protocol):
    exchange: str                                   # "binance"
    async def fetch_candles(self, symbol: str, timeframe: str, start: int, end: int) -> list[Candle]
        # closed candles with start <= t < end, paginated, in time order
    async def fetch_symbols(self) -> dict[str, SymbolInfo]
    async def fetch_fees(self) -> dict[str, FeeSchedule]     # default maker/taker per symbol
    async def now(self) -> int                              # exchange server time, ms

class CandleStore(Protocol):
    def read(self, exchange: str, symbol: str, timeframe: str, start: int, end: int) -> list[Candle]
    def write(self, exchange: str, symbol: str, timeframe: str, candles: Sequence[Candle]) -> None  # merge, dedupe by t
    def coverage(self, exchange: str, symbol: str, timeframe: str) -> list[tuple[int, int]]       # stored [start, end) ranges
    def fingerprint(self, exchange: str, symbol: str, timeframe: str, start: int, end: int) -> str # sha256 of the candles in range
    def list(self) -> list[DatasetInfo]

class SymbolInfoStore(Protocol):
    def load(self, exchange: str) -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule], int] | None  # with fetched_at
    def save(self, exchange: str, symbols: Mapping[str, SymbolInfo], fees: Mapping[str, FeeSchedule], fetched_at: int) -> None

@dataclass(frozen=True) class DatasetInfo: exchange, symbol, timeframe: str; start: int; end: int; candles: int; gaps: int
```

**MarketDataService** (`application/market_data.py`):

```python
class MarketDataService:
    def __init__(self, source: MarketDataSource, candles: CandleStore, symbols: SymbolInfoStore,
                 clock: Callable[[], int], symbol_max_age_ms: int = 24 * 3600 * 1000) -> None
    async def symbols(self) -> dict[str, SymbolInfo]          # cached; refreshed when older than max age
    async def fees(self) -> dict[str, FeeSchedule]
    async def download(self, symbol: str, timeframe: str, start: int, end: int) -> DownloadReport
    def load(self, symbol: str, timeframe: str, start: int, end: int) -> LoadedCandles
    def list(self) -> list[DatasetInfo]

@dataclass(frozen=True) class DownloadReport: symbol, timeframe: str; start, end: int
    downloaded: int; already_stored: int; gaps: list[tuple[int, int]]; warnings: list[str]
@dataclass(frozen=True) class LoadedCandles: candles: list[Candle]; fingerprint: str; gaps: list[tuple[int, int]]
```

- **download** checks that the symbol exists (`unknown_symbol` with a hint listing close matches), rounds `start` down and `end` down to the timeframe, never asks for the current unclosed candle (`end` is capped at the start of the current candle by `source.now()`), downloads only the ranges not already stored, writes them, and reports gaps (missing candles the exchange did not return, for example during maintenance).
- **Data checks** before writing: times strictly increasing and aligned to the timeframe, `l <= min(o, c)`, `h >= max(o, c)`, `v >= 0`. Bad candles are dropped and counted in `warnings`.
- **load** returns what is stored in the range with its fingerprint and gaps. It never downloads (the backtest use case calls `download` first).

**CCXT source:** `ccxt.async_support.binance` with `enableRateLimit=True`, no API keys. Pages of 1,000 candles. Retries network errors 3 times with backoff. `fetch_symbols` uses `load_markets()` and parses each market's raw `info` with `binance_rules.parse_symbol_info`. Spot markets only (`market["spot"]`). Always closes the exchange client.

**binance_rules.py:** `parse_symbol_info(raw: Mapping[str, Any]) -> SymbolInfo` reads Binance's `exchangeInfo` symbol JSON: `status`, `baseAsset`, `quoteAsset`, `baseAssetPrecision`, `quoteAssetPrecision`, `orderTypes`, `ocoAllowed`, `otoAllowed`, filters `PRICE_FILTER`, `LOT_SIZE`, `MARKET_LOT_SIZE`, `NOTIONAL` (and old `MIN_NOTIONAL`, mapped to `NotionalFilter` with `apply_min_to_market = applyToMarket`). Unknown order types are ignored. Unknown filters are ignored.

**Parquet store:** one file per dataset at `<data_dir>/candles/<exchange>/<symbol>/<timeframe>.parquet`, columns `t` (int64), `o, h, l, c, v` (float64), sorted by `t`. Writes go to a temporary file and are then renamed (no half-written files). The fingerprint is the sha256 of the candles' bytes in the range, in a fixed format, so the same data always gives the same fingerprint. Symbol info is stored as JSON at `<data_dir>/symbols/<exchange>.json` (Decimals as strings).

## Tasks

1. One builder: everything above. The builder may run the network test once to record `binance_exchange_info_sample.json` (public data, three symbols only).

## Acceptance criteria

- **AC1** `parse_symbol_info` on the recorded sample gives the right filters for BTCUSDT, ETHBTC and BNBUSDT, and the result works with F03 `validate_order`.
- **AC2** With fakes: download stores the candles, a second download of the same range downloads nothing, an overlapping range downloads only the missing part, and the current unclosed candle is never stored.
- **AC3** Gaps from the source are reported and not filled. Bad candles (high below the close, unaligned time, duplicate time) are dropped and reported.
- **AC4** Parquet: writing, merging, reading a range, coverage, and the fingerprint (same data, same fingerprint; one changed candle, a different fingerprint). A write interrupted before the rename leaves the old file intact.
- **AC5** The symbol cache is used while fresh and refreshed when old (clock fake). Unknown symbols raise `unknown_symbol` with suggestions.
- **AC6** (network) A real download of BTCUSDT 1h for 3 days from Binance returns 72 candles, stores them, and `load` gives the same fingerprint twice.
- **AC7** All gates are clean. The architecture test passes: `application` does not import `adapters`, and ccxt, pandas and pyarrow are used only in adapters.

## Test plan

Unit tests with the fakes and a temporary data folder. One `network` test for AC6.

## Progress

- 2026-12-07: spec written. Built (41 tests + 1 network test: 72 real BTCUSDT 1h candles, stable fingerprint). Lead added pandas to the domain forbidden imports. Tester started. Note: gaps are re-requested on each download (not stored).
- 2026-12-07: tester: all criteria and 9 probes pass, no bugs (22 tests added). Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest backend/tests/application backend/tests/adapters backend/tests/test_architecture_f08.py
uv run pytest -m network       # real Binance public endpoints, ~1 min
```

**How it was tested:**

- 41 builder tests and 22 tester tests (17 offline, 5 network).
- Real Binance: BTCUSDT 1h for 10 days gave 240 candles with no gaps. The same range again downloaded 0. Extending by 2 days downloaded 48, and the fingerprint of the first 10 days did not change. BTCUSDT 1m up to now never stored the open minute. Live filters parse, and a limit order at the current price validates.
- With fakes: gaps reported and not filled; bad candles (high below the close, unaligned time, duplicate) dropped with warnings; the symbol cache refreshed exactly at its maximum age; an interrupted Parquet write keeps the old file; the Parquet schema is `t` int64 and `o,h,l,c,v` float64, sorted and unique.
- The architecture tests prove `application` does not import ccxt, pandas or pyarrow. The lead also added `pandas` to the domain's forbidden imports.

**Known limits and notes:**

- Gaps are not stored, so they are asked for again on each download.
- One symbol refresh calls `load_markets` twice (symbols and fees).
- `load` does not cap at now (it only reads what is stored).
- A spot market whose info fails to parse is skipped.
- `TIMEFRAME_MS` lives in `application/ports.py`.
- pandas is a backend dependency, but no code imports it yet.
