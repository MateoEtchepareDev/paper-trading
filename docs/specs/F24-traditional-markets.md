# F24 Traditional markets (yfinance)

Status: in progress. Requirement: R1 ([architecture.md](../architecture.md) "Stock and ETF data"; [design.md](../design.md) "Annualisation"). Depends on F02/F03 (market data and the candle store), F10 (backtests) and F19 (charts).

## Goal

Download stocks and ETFs (for example AAPL, SPY or QQQ) through yfinance, store them like crypto candles, chart them, and backtest and sweep strategies on them, with the market's own rules: trading sessions, 252-day annualisation, no fractional-crypto lot sizes, and a stock fee model. This is for personal use: data stays local and is never redistributed. yfinance is unofficial, so it sits behind the existing `MarketDataSource` port and can be replaced.

## Decisions

- **Source:**
  - `adapters/outbound/market_data/yfinance_source.py` implements `MarketDataSource` for the venue `yahoo`.
  - Symbols are Yahoo tickers (`AAPL`, `SPY`, `^GSPC` for indexes, read-only).
  - The symbol registry gets `venue` and `asset_class` (`crypto`, `stock`, `etf`, `index`); crypto symbols are unchanged.
  - `yfinance` is a pinned dependency, imported lazily, so the app starts without it reaching the network.
- **Timeframes and limits** (Yahoo's):
  - `1d` and `1wk` without limit;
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

## Result

_Not finished._
