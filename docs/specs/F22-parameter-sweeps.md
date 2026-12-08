# F22 Parameter sweeps

Status: in progress. Requirements: R11, R15. Use case U14 ([design.md](../design.md) "Parameter sweep (U14)"). Depends on F10 (backtests), F11 (runs), F18 (guard and holdout).

## Goal

Run one saved strategy version over a grid of parameter values, see the results as a ranked table and a heatmap, and be warned when the best result is an isolated peak rather than a stable area. Every combination counts as an attempt, so a sweep cannot be used to hide overfitting.

## Decisions

- **Input:**
  - strategy name and version, symbol, timeframe, period, fees and settings, as `run_backtest` takes them;
  - a `grid`: for each swept parameter, a list of values, or `{from, to, step}`. Parameters not in the grid keep their defaults or the given values.
- **Validation before anything runs:**
  - every swept name is a declared parameter of that version, and every value has the parameter's type and range;
  - at most **200 combinations** (the design's limit), at least 2;
  - errors carry field locations such as `grid.fast` or `grid.fast[2]`, with hints.
- **Attempts:** all combinations are recorded as attempts (R11) **before** the first job starts, through the guard's normal path. An identical combination that already ran (same code, params, data, settings) is reused, not counted twice: the guard's existing dedupe.
- **Execution:**
  - each combination is a normal backtest job through the F10 use case, saved as a run tagged with `sweep_id`;
  - they run in parallel up to the existing worker limit;
  - a sweep can be cancelled: jobs not started do not run, and their attempts stay counted, because the person saw the grid.
- **Sweep record:** `sweeps` table (migration): id `S-xxxxxxxx`, strategy, version, settings, grid, status (`running`, `done`, `cancelled`, `failed`), the created time, and the run ids.
- **Results:**
  - a ranked table (sortable by any F05 metric: default total return; also Sharpe, deflated Sharpe, drawdown, trades, profit factor), with the guard warnings per row;
  - a heatmap for two chosen parameters (other parameters fixed at the chosen values, or best over them), with cells colored by the chosen metric and empty cells for failed runs.
- **Isolated-peak warning:** the best cell's metric is compared with the mean of its grid neighbours (up to 8 in 2-D, 2 in 1-D). The warning `isolated_peak` fires when the neighbours' mean is below half of the best (for positive values), or when the best is the only positive cell among its neighbours.
  - The message names the best cell and its neighbours' values.
  - Plus the deflated Sharpe of the best run with the sweep's attempt count.
- **Holdout:** a sweep runs on the visible data only. The person can validate the chosen best run on the holdout with the existing `validate_on_holdout` (F18), which warns on repeated looks.
- **Surfaces:**
  - MCP `run_sweep` (returns the sweep id at once), `get_sweep` (status, progress, the table, the heatmap data and warnings) and `cancel_sweep`;
  - REST `POST /api/sweeps`, `GET /api/sweeps`, `GET /api/sweeps/{id}` (with `x`, `y` and `metric` query parameters) and `POST /api/sweeps/{id}/cancel`;
  - Web: a **Sweep** page (from the strategy or a run: "Sweep parameters"), with the grid form, progress, the ranked table linking to each run, and the heatmap in plain HTML and CSS (accessible table semantics, values on focus and hover, a colour scale with a legend that works in both themes).
- The guide gets a Sweeps section warning that a sweep spends attempts and how to read the isolated-peak warning.

## Files

```
backend/src/papertrading/application/sweeps.py
backend/src/papertrading/domain/sweep/{grid,peak}.py
backend/src/papertrading/adapters/outbound/storage/sweep_store.py, database.py (migration)
backend/src/papertrading/adapters/inbound/{mcp/sweep_tools.py, rest/routes/sweeps.py}
web/src/pages/SweepPage.tsx, web/src/components/sweep/{SweepForm,SweepTable,SweepHeatmap}.tsx, i18n
backend/tests/... test_f22_*; web/tests/*; web/e2e/f22-sweep.spec.ts
```

## Acceptance criteria

- **AC1** Validation:
  - an unknown parameter, a wrong type, a value out of range, 201 combinations, 1 combination, and a bad `{from, to, step}` each give a field error at the right location;
  - nothing is recorded as an attempt when validation fails.
- **AC2** Attempts:
  - a 3×4 sweep raises the attempt count by 12 before any job runs;
  - rerunning the same sweep adds 0;
  - one changed value adds only the new combinations;
  - a cancelled sweep keeps its counted attempts and leaves no job running.
- **AC3** Results:
  - on a deterministic fixture strategy with a hand-computable return per combination, the table's ranking and every heatmap cell equal hand values;
  - sorting by each metric works;
  - a failed combination shows as an empty cell with its error.
- **AC4** The isolated peak fires on a hand-built grid with one spike, and not on a smooth hill; the deflated Sharpe of the best uses the sweep's attempt count.
- **AC5** The runs of a sweep are normal runs: listed by `list_runs` with their `sweep_id`, comparable with `compare_runs`, and validated with `validate_on_holdout`.
- **AC6** Web:
  - the form with field errors, progress while running, and the table and heatmap equal to the API;
  - the heatmap is reachable by keyboard with values announced;
  - axe finds 0 violations in both themes; no English in Spanish.
- **AC7** MCP: a session calls `run_sweep`, polls `get_sweep` to done, and reads the warnings, all through the MCP protocol.
- **AC8** All gates pass.

## Progress

- 2026-12-08: spec written.

## Result

_Not finished._
