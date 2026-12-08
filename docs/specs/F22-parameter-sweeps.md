# F22 Parameter sweeps

Status: **done** (2026-12-08). Requirements: R11, R15. Use case U14 ([design.md](../design.md) "Parameter sweep (U14)"). Depends on F10 (backtests), F11 (runs), F18 (guard and holdout).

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
- Backend builder done; 1,800 tests pass (60 for F22). AC1 to AC5 and AC7 are covered, with hand values; AC7 runs through the real MCP protocol.
  - Files: `domain/sweep/{grid,peak}.py`, `application/sweeps.py`, migration 12 (the `sweeps` table and `runs.sweep_id`), `sweep_store.py`, MCP `sweep_tools.py`, REST `routes/sweeps.py`, and the guide's Sweeps section (short: the guide is capped at 2,500 words).
  - Deviations:
    - `SWEEP_WORKERS = 4`, since no backtest worker limit existed;
    - strategies declare no ranges, so a value is checked only for its declared type and that it is finite;
    - the heatmap takes the best over the other parameters (the "fixed values" option is not built);
    - an attempt recorded before its run finishes gets its Sharpe filled in later (COALESCE);
    - cancel waits for started runs, and unstarted runs end failed with `sweep_cancelled`;
    - MCP errors carry the location as a message prefix;
    - REST `GET /api/runs` has no `sweep_id` filter (MCP `list_runs` has one; a sweep's view lists its run ids).
  - Lead re-checked the isolated-peak hand values.
- Web builder done:
  - the Sweep page (form, progress, cancel, ranked table, heatmap as a real table with focusable cells, legend and peak warning) and the sweeps list, with links from runs and strategy versions;
  - 282 web unit tests; its e2e passes (3); 249.89 KB of gzipped JS.
  - Per-row guard warnings show as a count (their text is translated on the run page). Integer checks are left to the backend (a JSON 95.0 reads as 95).
- Lead: the heatmap returns `run_ids` beside `cells`, the run behind each value, so every cell links to its run past the table's 50-row cap. Tested against the table; the web uses it.
- Tester: 41 backend tests and 4 web tests, by hand. It found 3 bugs, and the lead fixed them:
  1. A value listed twice ran and counted twice. Now refused at `grid.<name>[i]` before any attempt; 1 and 1.0 of a float parameter are the same value.
  2. A cancel after every run had started reported `done`. It now reports `cancelled`.
  3. With only `x` given, the default `y` could equal `x` (the stored keys are sorted). It is now the first other swept parameter.
- Also fixed by the lead:
  - the range texts said "both ends included". `to` is included only when a step lands on it; the backend hint and both languages now say so.
  - a sweep-level failure now cancels its waiting and running jobs.
- Gates: 1,840 backend tests; 286 web unit tests; full e2e 88 passed; 249.93 KB of gzipped JS; lint, typecheck, ruff and pyright clean.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest -q backend/tests -k f22
cd web; npx vitest run tests/sweeps-fields.test.ts tests/sweeps-views.test.tsx tests/f22-tester.test.tsx
npm run build; npx playwright test e2e/f22-sweep.spec.ts
```

Manual check: open a run or a strategy version and choose "Sweep parameters". Tick two parameters, give lists or from/to/step (the form shows how many combinations, and so how many attempts), then Start. Watch the progress, sort the table, and open a heatmap cell's run. MCP: `run_sweep`, `get_sweep`, `cancel_sweep`, and `list_runs(sweep_id=...)`.

**How it was tested:**

- A deterministic fixture strategy whose return is qty × ext / 10, with one failing combination: the ranking, the heatmap cells and their run ids equal hand values.
- Attempts:
  - all are counted before any job runs;
  - a rerun adds 0;
  - an overlapping plain run counts once;
  - a cancel keeps the count and runs nothing more.
- Isolated peak: the 1-D and 2-D edges, ties, negatives, all failed, and a mean exactly half.
- Restart: an open sweep ends failed and its runs are recovered.
- MCP through the real protocol, and REST.
- Web: the form errors by location, the heatmap as a keyboard-reachable table, the table and heatmap equal to the API, axe in both themes, Spanish.

**Known limits:**

- The heatmap shows the best over the other parameters; there is no option to fix them.
- Strategies declare no parameter ranges, so only types are checked.
- The sweep's deflated Sharpe uses the sweep's own attempt count, while each run's own deflated Sharpe uses the guard's overlapping count (they differ when plain runs overlap).
- `SWEEP_WORKERS = 4`.

