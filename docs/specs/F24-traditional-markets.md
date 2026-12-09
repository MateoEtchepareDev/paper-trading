# F24 Traditional markets (yfinance)

Status: **done** (2026-12-08). Requirement: R1 ([architecture.md](../architecture.md) "Stock and ETF data"; [design.md](../design.md) "Annualisation"). Depends on F02/F03 (market data and the candle store), F10 (backtests) and F19 (charts).

## Goal

Download stocks and ETFs (for example AAPL, SPY or QQQ) through yfinance, store them like crypto candles, chart them, and backtest and sweep strategies on them, with the market's own rules: trading sessions, 252-day annualisation, no fractional-crypto lot sizes, and a stock fee model. This is for personal use: data stays local and is never redistributed. yfinance is unofficial, so it sits behind the existing `MarketDataSource` port and can be replaced.

## Decisions

- **Source:**
  - `adapters/outbound/market_data/yfinance_source.py` implements `MarketDataSource` for the venue `yahoo`.
  - Symbols are Yahoo tickers (`AAPL`, `SPY`, `^GSPC` for indexes, read-only).
  - The symbol registry gets `venue` and `asset_class` (`crypto`, `stock`, `etf`, `index`); crypto symbols are unchanged.
  - `yfinance` is a pinned dependency, imported lazily, so the app starts without it reaching the network.
- **Timeframes and limits** (Yahoo's):
  - `1d` without limit (`1wk` was dropped: the app's timeframe table has no weekly candle, and daily covers backtests);
  - `1h` for the last 730 days;
  - `5m` and `15m` for the last 60 days;
  - `1m` for the last 7 days.
  - A request beyond a limit is refused, before fetching, with a field error and a hint naming the limit. The limits are constants in the adapter.
- **Prices:**
  - adjusted for splits and dividends (`auto_adjust=True`), so backtests see continuous prices; the data fingerprint records "adjusted";
  - volumes are shares;
  - timestamps are UTC milliseconds like crypto, and daily candles are stamped at the session's open in UTC.
- **Sessions:**
  - candles exist only in trading hours; nights, weekends and holidays are **not gaps**;
  - the gap checker (F02/F03) takes the symbol's calendar: a missing session candle inside trading hours is still a gap;
  - the calendar comes from the candles themselves: a regular-hours flag per timeframe, US equities 09:30 to 16:00 America/New_York, holidays as days without candles. No calendar library.
- **Exchange rules for stocks:**
  - lot size 1 share (fractional off), tick 0.01, min notional 1 USD;
  - fee preset `stock_zero` (0, the default for stocks) or `stock_bps` (a bps rate given by the user);
  - no BNB discount, and the quote currency is USD.
  - A stock symbol's wallet is a separate `USD` quote balance in the backtest's own capital; live trading is out of scope here (see below).
- **Metrics:** annualisation uses 252 days for `stock`, `etf` and `index`, and 365 for crypto (the design's table). Sharpe, Sortino, Calmar, APR and the deflated Sharpe all take it from the symbol.
- **Live:** live runs, bots and agent sessions on Yahoo symbols are **refused** with `live_unavailable` and the hint "Yahoo data is delayed and has no order book; backtest only". The market's delayed quotes are not a fair fill source. Charts can poll the last daily candles.
- **Surfaces:**
  - MCP `download_data`, `list_symbols`, `get_candles` and `run_backtest` accept Yahoo symbols (the venue is inferred, or given as `yahoo`);
  - `list_symbols(asset_class=...)`;
  - REST the same;
  - Web: the Data page can add a Yahoo symbol, and the symbol pickers show the asset class with a badge.
- **Tests:** no network. A fake `yfinance`-shaped downloader returns recorded frames (stored as small CSV fixtures in tests). One lead smoke run fetches `SPY 1d` for a month from the real Yahoo (manual, once, not in CI).

## Files

```
backend/src/papertrading/adapters/outbound/market_data/yfinance_source.py
backend/src/papertrading/domain/exchange/{symbols,rules}.py (asset class, stock rules), domain/market/calendar.py
application/market_data.py (venue routing, limits), metrics (annualisation by asset class)
web: Data page symbol add, badges, i18n
backend/tests/... test_f24_*, fixtures/yahoo/*.csv; web/tests/*; web/e2e/f24-stocks.spec.ts
```

## Acceptance criteria

- **AC1:**
  - Download `AAPL 1d` and `SPY 1h` from the fake source: the candles are stored, adjusted, with UTC times; a second download fetches only the missing range.
  - Weekend and holiday gaps are not reported, while a missing session hour is.
- **AC2:** Limits: `1m` beyond 7 days, `5m` beyond 60 days and `1h` beyond 730 days are each refused before any fetch, with field errors.
- **AC3:**
  - A backtest on `SPY 1d` with a buy-and-hold fixture: fills, fees (zero and bps) and the metrics equal hand values with 252-day annualisation;
  - the same equity path on a crypto symbol gives the 365-day values;
  - lot size 1 and tick 0.01 are enforced.
- **AC4:**
  - Live runs, bots and agent sessions on a Yahoo symbol are refused with `live_unavailable` and the hint.
  - Sweeps and the bar magnifier work on Yahoo daily and hourly data.
- **AC5:** MCP and REST list symbols by asset class and download them; `get_candles` returns them.
- **AC6:**
  - Web: add a Yahoo symbol on the Data page, see the badge, chart it, and backtest it from the form.
  - axe finds 0 violations; no English in Spanish.
- **AC7:**
  - All gates pass with no network access.
  - The lead's one real smoke fetch is recorded in Progress.

## Progress

- 2026-12-08: spec written.
- Lead: `yfinance 1.7.0` added (pinned by `uv.lock`). **Smoke fetch** of the real Yahoo data (AC7), once:
  - `yf.download("SPY", start="2026-11-02", end="2026-12-01", interval="1d", auto_adjust=True, multi_level_index=False)` gives 20 rows (no row on Thanksgiving), columns `Close, High, Low, Open, Volume`, and a **tz-naive** `DatetimeIndex` of dates.
  - `period="5d", interval="1h"` gives 35 rows indexed in **America/New_York**, from 09:30 each session (7 per day).
  - yfinance emits pandas deprecation warnings (inplace); the adapter must silence them.
- Builder done; 1,934 backend tests and 299 web unit tests pass, and its e2e passes (2).
  - New: `yfinance_source.py` (a downloader seam, limits and time zones), `domain/market/{calendar,stocks}.py`, CSV fixtures, and a web asset-class badge with a Yahoo add form.
  - Deviations:
    - intraday annualisation is 252 × session bars per day;
    - `stock_bps` is reachable through the symbol registry only;
    - the Data list refetches after a download (a plain invalidate left it stale in the e2e).
- Tester: 45 tests, by hand:
  - DST at 13:30 and 14:30 UTC, hourly DST, weekends and holidays, in-session gaps;
  - every limit boundary, refused before any fetch;
  - lot size, tick and min notional, and Sharpe at √252 and √1764 for 1h;
  - live, bots and agent sessions refused with the Yahoo hint (wallet untouched), the magnifier within 7 days, and `^GSPC` read-only.
  - Bugs found:
    1. the half day after Thanksgiving was reported as a gap (a fixed 16:00 close);
    2. the limit hint's "on or after" date was itself refused;
    3. `1wk` was in the spec but unsupported (dropped from the spec, see above);
    4. holiday days were refetched on every download.
  - Fixes:
    - US early closes at 13:00 (Black Friday, Christmas Eve on a weekday, and July 3 on a weekday) are not gaps;
    - the limit hint names the exact earliest instant (now − limit, rounded up to the step), which is accepted;
    - fetched ranges are remembered in SQLite (migration 14, `fetched_ranges`; shared with crypto), so holidays are not fetched twice;
    - a rebalance on a Yahoo symbol gives the Yahoo hint.
  - Lead: only ranges older than a settle window are remembered: 24 h for Yahoo, whose data can arrive late, and 2 candles for crypto. Recent holes are fetched again, and a test covers it.
- Gates: 1,986 backend tests; 299 web unit tests; full e2e 92 passed; 251.27 KB of gzipped JS; lint, typecheck, ruff and pyright clean.
- Noted, not in scope: `metrics.sharpe` uses the population stdev while `sharpe_per_period` uses the sample stdev, which differ by √(n/(n−1)). It predates F24; it is listed for the whole-project review.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest -q backend/tests -k f24
cd web; npx vitest run tests/f24-stocks.test.tsx; npm run build; npx playwright test e2e/f24-stocks.spec.ts
```

Manual check: on the Data page, add `SPY` (Yahoo) at `1d`. It downloads with a "stock/ETF" badge. Chart it, then backtest it from the form (fees are 0 by default; Sharpe is annualised with 252 days). Starting a live run, bot or agent on it is refused with the Yahoo hint.

**How it was tested:**

- Recorded Yahoo-shaped frames (CSV fixtures), with no network; the lead made one real smoke fetch, shown in Progress.
- Times:
  - DST at 13:30 and 14:30 UTC;
  - sessions and half days;
  - the gaps rules.
- Limits: every limit's boundaries.
- Fetch economy: repeat downloads fetch only new or recent ranges.
- Stocks:
  - lot size, tick and min notional;
  - fees;
  - Sharpe by hand at √252 (daily) and √1764 (1h).
- Live refusals everywhere, sweeps, the magnifier within 7 days, `^GSPC` read-only, and the web add form, badges and Spanish.

**Known limits:**

- No `1wk`.
- Backtest only: no live trading on Yahoo symbols.
- The `stock_bps` fee is set in the symbol registry, not in the UI.
- Intraday annualisation is 252 × the session bars per day.
- Calendar half days: only Black Friday, Christmas Eve and July 3.
- yfinance is unofficial, behind a replaceable port. Personal use; data stays local.

