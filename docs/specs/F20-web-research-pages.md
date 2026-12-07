# F20 Web: Strategies, Runs, Run detail, Compare, Live, Data

Status: **done** (2026-12-08). Requirements: R14 (and R5, R6, R11, R13 as shown in the web app). Depends on F10 to F13, F16, F18 and F19.

## Goal

The person sees and checks the LLM's work: strategies and their versions, every backtest with its metrics and warnings, trades on the price chart, comparisons with the attempt counts, live runs, and the stored data. The person can also start a backtest, a live run or a download from the web, using the same rules as the LLM.

## Decisions

- **Backend addition:** `GET /api/data/candles?symbol&timeframe&exchange&start&end` reads the stored Parquet data, which is the data a backtest used, not the exchange.
  - At most 20,000 candles. If the range has more, it returns the next larger timeframe that fits and says so (`resampled_from`, `timeframe`).
  - Holdout data is never returned while the holdout is active (F12 rule), so the web app cannot reveal it to an LLM that reads the screen. The cut-off is stated in the response.
- **Pages:**
  - **Strategies:** a list with versions, the last save, and the runs and attempts per version. A version page shows its code (read-only, monospaced, with line numbers and simple Python highlighting, no editor library), notes, parameters with defaults, and its runs. Buttons: Validate (dry run, shows the result or the error with its line) and New backtest (prefilled).
  - **Runs:**
    - A table with paging, filters (strategy, symbol, timeframe, status, minimum round trips) and sorting by any metric column, the same as `list_runs`.
    - The attempt count and guard warnings are visible per row.
    - Rows can be ticked to compare (2 to 10).
    - A New backtest form: strategy@version, symbol, timeframe, period, parameters (a form from the parameter defaults, and a JSON view), fees and slippage preset, order size mode and pyramiding.
    - Errors are shown with their hints.
  - **Run detail** (`/runs/:id`):
    - A header with status, the request, the fingerprint and a "repeat" link that prefills the form.
    - The metrics in the groups of design.md section 9, for all trades and split into longs and shorts.
    - The guard panel: attempts, deflated Sharpe, PSR, t-stat, bootstrap interval and warnings in plain words.
    - The candle chart with trade entry and exit markers.
    - The equity and drawdown charts, with buy and hold.
    - The monthly and yearly returns table.
    - The trades table (paged; a row click centres the chart on that trade), orders, fills and logs.
    - Validate on holdout, enabled only when the holdout is on and not yet used for this run.
  - **Compare** (`/compare?ids=`):
    - Runs side by side, sortable by any metric.
    - The differences in request and parameters highlighted, the best value per row marked, and the attempt counts shown.
    - Equity curves overlaid, each normalised to 100 at its start.
  - **Live:**
    - A list of runs with status, symbol, timeframe, P&L (realised and unrealised), return, APR, drawdown, runtime and stops, plus Stop and Stop-and-close (a confirmation names the run).
    - A start form: strategy@version, symbol, timeframe, budget and stops, with the limit and the free balance shown.
    - The detail (`/live/:id`, the target of F19's sub-wallet link) has the equity chart, the candle chart with fills, orders, fills, the run's events, the risk stop levels drawn as lines, and the gap history.
  - **Data:** stored datasets with exchange, symbol, timeframe, range, candles and gaps. A download form with progress, then the list refreshes. Clicking a dataset opens a quick candle preview.
- **Charts:** reuse F19's `CandleChart`. Add `EquityChart` (line and drawdown area, theme tokens), `MonthlyReturns` (HTML table with token colours) and `MetricsTable`. Metric names and help texts are translated; values come as strings and codes from the API.
- **Long tasks:**
  - A backtest started from the web shows "running" and polls `GET /api/runs/{id}` until it is done (the backend waits up to its configured limit, then returns the id, F10).
  - Downloads show progress the same way.
  - Leaving the page does not cancel them.
- **Person and LLM parity:** the web uses the same REST routes as MCP's services, so the rules, errors, attempt counting and holdout hiding are identical. Nothing here is person-only except what F13 already marks.

## Files

```
backend/src/papertrading/adapters/inbound/rest/routes/data.py   # + candles
backend/tests/adapters/rest/test_f20_rest.py
web/src/pages/{Strategies,StrategyVersion,Runs,RunDetail,Compare,Live,LiveDetail,Data}Page.tsx
web/src/components/{EquityChart,MonthlyReturns,MetricsTable,GuardPanel,CodeView,BacktestForm,LiveStartForm,RunPicker}.tsx
web/tests/*.test.tsx, web/e2e/research.spec.ts
```

## Tasks

1. Builder: the candles route, the eight pages and their components, and tests. E2E uses `PT_FAKE_MARKET=1` plus the host sandbox (F19). For backtests it uses a small stored dataset written by the test setup (no internet).
2. Tester: in the browser, check numbers against the API and the holdout hiding, then run a backtest, a comparison, a live run start and stop, and a download through the UI.

## Acceptance criteria

- **AC1** The candles route returns stored candles, resamples above 20,000 with a flag, never returns holdout candles while the holdout is active, and gives clear errors for missing data.
- **AC2** Strategies: versions, code and runs are listed. Validate shows a pass, or the error with its line and hint. New backtest is prefilled.
- **AC3** Runs: the filters, sorting by every metric and paging match `GET /api/runs`. Attempts and warnings are visible. The selection opens Compare.
- **AC4** Run detail:
  - every metric shown equals the API value (strings, formatted only);
  - trade markers sit at the trades' times and prices;
  - the equity, drawdown and buy-and-hold charts and the monthly table match the API;
  - the guard panel shows the warnings;
  - holdout validation follows the F12 rules.
- **AC5** Compare: up to 10 runs, sortable, with the differences highlighted, the best values marked and the normalised equity overlay.
- **AC6** Backtest from the web: the form runs a backtest; while running and when done it shows the result; validation errors show at the fields with their hints; the attempt counter rises by one, the same as through MCP.
- **AC7** Live: start (within the run limit and the free balance), view, and stop or stop-and-close. Numbers equal `GET /api/live`. Risk stops are drawn. Events appear live. The F19 sub-wallet link opens the run.
- **AC8** Data: the list matches `GET /api/data`; a download through the form appears with its range; the preview draws.
- **AC9** axe finds 0 violations on all eight pages in both themes; keyboard use works; there is no English in Spanish; numbers are formatted per language.
- **AC10** All web and backend gates pass, and the gzipped JS stays under 400 KB.

## Progress

- 2026-12-08: spec written. Builder started.
- 2026-12-08: built. 164 Vitest tests, 55 Playwright tests, 1,168 backend tests; 203.5 KB of gzipped JS. Seeded Parquet candles make e2e backtests run offline.
  - Accepted deviations: metrics stay JSON numbers (the F13 contract; the web only formats them); the backtest form has only the `RunIn` fields; the run count per version; the holdout button is enabled while the holdout is on; download progress is indeterminate.
  - Sent back (fix round 0):
    - the monthly table, long/short split and buy-and-hold were missing, although F07 computes them (REST exposed only a subset);
    - guard warnings, compare differences and live events reached the web as English sentences instead of codes (architecture rule);
    - live stop levels and open orders were not drawn;
    - LiveDetail was not in the axe list.
- Fix round 0 done:
  - `GET /api/runs/{id}/report` gives the full F07 metrics: monthly and yearly, all/long/short, risk and benchmark, plus the guard. A test checks it equals `compute_metrics`.
  - The equity route returns a buy-and-hold `benchmark` series.
  - Warnings are persisted as `notices` (code, values, message) and translated by code in the web.
  - Compare returns structured differences.
  - Live events map to F17 kinds.
  - Live runs expose structured stops, and price stops and open orders are drawn.
  - LiveDetail is in the axe list.
  171 Vitest tests, 56 Playwright tests and 1,172 backend tests pass; 207.2 KB of gzipped JS. Download warnings and the clipped-end note stay in English (no code yet). The sandbox webServer once failed to bind its port. Tester started.
- Tester (9 Playwright tests; full suite 65 of 65, twice). Passed:
  - every metric, the split and guard cells equal the report;
  - 2 markers per trade;
  - no candle at or after the holdout cutoff on any page;
  - a web backtest adds exactly 1 attempt, and a bad form adds 0;
  - best marks in Compare;
  - stop lines for API-started runs;
  - keyboard use; axe.
  Found:
  - the live start form had no `stop_below`/`stop_above` fields;
  - the e2e port pick could land in Windows' excluded port ranges (WinError 10013), the cause of the earlier sandbox bind failure.
  Also: a second look at the holdout is allowed with a warning (the F12 design), not an error.
- Fix round 1 (lead):
  - The live start form has stop below and stop above fields with hints (en/es), and a lead e2e test checks that a web-started run draws both lines.
  - Playwright asks the OS for free ports (binding to 0) instead of picking random numbers.
  - Fixed 9 strict type errors in the tester's spec. The tester had reported a clean typecheck; these failed the build, so e2e had been running an old `dist`.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
cd web
npm run lint && npm run typecheck && npm run test && npm run build
npx playwright test          # fake market, host sandbox and seeded candles; no internet; about 3.5 min
uv run pytest backend/tests/adapters/rest/test_f20_rest.py   # from the repo root
```

Manual check: after an LLM backtest, open `/runs` and click the run. Its metrics, guard panel, trades on the chart and monthly table should match what the LLM reported.

**How it was tested:**

- 171 Vitest tests and 66 Playwright tests against the real backend.
- Every metric (all, long and short), the guard values and the trade markers equal `GET /api/runs/{id}/report`. The report equals `compute_metrics` in a backend test.
- No stored candle at or after the active holdout cutoff on any page.
- A web backtest counts exactly 1 attempt, and a rejected form counts 0.
- Compare marks the best Sharpe and the best drawdown correctly, and shows structured differences.
- Live runs start from the web with all four stops, the price stops and open orders are drawn, stop and stop-and-close work, and the sub-wallet disappears after a stop.
- Spanish via codes for warnings, events and errors.
- Keyboard selection and form submit.
- axe: 0 violations on all eight pages in both themes.
- 1,172 backend tests.

**Known limits and notes:**

- The backtest form has the `RunIn` fields only; fee and slippage presets, order size mode and pyramiding are not REST options yet.
- Download warnings and the clipped-end note have no codes yet, so they show in English.
- Download progress is indeterminate.
- A second look at the holdout is allowed with a warning (F12).
- Metrics are JSON numbers (the F13 contract); the web only formats them.

  The full Playwright suite passed 66 of 66 twice in a row, with no flakes; 1,172 backend tests pass; ruff and pyright are clean; 212.4 KB of gzipped JS. Done.
