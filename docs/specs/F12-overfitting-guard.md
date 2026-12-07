# F12 Overfitting guard, holdout and significance

Status: **done** (2026-12-07). Requirements: R11 (and R9). Depends on F07, F10, F11.

## Goal

The LLM cannot fool itself (or the person) with a result that is luck. Every attempt is counted. Each result carries its significance, adjusted for how many attempts were tried on the same data. Weak results are flagged in plain words. The person can hide the most recent data so that a strategy can be checked once on data it was never tuned on.

## Decisions

- **Attempts.** An attempt is one distinct (code hash, parameters, settings) tried on a symbol and timeframe. Repeating the exact same run is not a new attempt, since it gives the same result. Strategy names are ignored, so renaming does not reset the count. The count for a run is the number of attempts on the same symbol and timeframe whose period overlaps the run's period. Sweeps (F18) record each combination.
- **Reset is for the person only.** Attempts belong to an `epoch`, and a reset starts a new epoch, so the old attempts stay in the database. There is no MCP tool for it; the use case is wired to REST in F13 and the web app later.
- **Holdout with a frozen cutoff.** The setting `holdout_pct` (default 0, off; initial value from `PT_HOLDOUT_PCT`) is stored in the database. The first time a symbol and timeframe are used while it is above 0, the app freezes a cutoff: `latest stored candle - holdout_pct % of (latest - earliest stored candle)`. Everything from the cutoff on is hidden from `run_backtest`, `validate_strategy` and sweeps. Their end is clipped to the cutoff, with a note, and a period entirely after it gives `holdout_period` with a hint. New data downloaded later is after the cutoff, so it stays hidden too. Changing `holdout_pct` is for the person only and clears the cutoffs.
  - **Why frozen:** a cutoff that moved with each request would let the LLM see the hidden data by asking for a later period.
- **`validate_on_holdout(run_id)`** runs the exact code, parameters and settings of a done run on `[cutoff, latest candle]` (downloading up to now first). It shows in-sample and holdout side by side and records the look. From the second look on, it warns: "the holdout has been used N times; each look makes it less trustworthy".
- **Statistics in the pure domain**, using only `math`, `statistics.NormalDist` and `random`; no SciPy. Bootstraps use a fixed seed, so results repeat exactly.

## Statistics (`domain/metrics/significance.py`)

All of them use the per-candle returns of the equity curve (`T` returns) or the closed round trips (`n`).

- **Per-period Sharpe** `SR = mean / stdev` of candle returns (not annualised), with skewness `g3` and kurtosis `g4` (not excess).
- **Probabilistic Sharpe** (Bailey and López de Prado, 2012): `PSR(SR*) = Φ((SR - SR*) · √(T-1) / √(1 - g3·SR + (g4-1)/4 · SR²))`.
- **Deflated Sharpe** (Bailey and López de Prado, 2014): `PSR(SR0)` with `SR0 = √V · ((1-γ)·Φ⁻¹(1 - 1/N) + γ·Φ⁻¹(1 - 1/(N·e)))`, where `γ ≈ 0.5772` and `N` is the attempts count. `V` is the variance of the per-period Sharpe across those attempts when there are 2 or more with a Sharpe, otherwise the estimate's own variance `(1 - g3·SR + (g4-1)/4·SR²)/(T-1)`. With `N = 1`, `SR0 = 0`, so DSR = PSR(0).
  - Shown as a percentage: "the probability that the true Sharpe is above zero".
- **t-statistic** of the mean round-trip P&L: `mean / (sd / √n)`, for `n >= 2`.
- **Bootstrap 95% interval of the total return**: 1,000 resamples of the round-trip returns (with replacement, seed 0), compounding each resample; percentiles 2.5 and 97.5. Needs `n >= 5`.
- Any value that cannot be computed is `None` (the F07 rule).

## Warnings (`domain/guard/warnings.py`)

Pure function from the metrics, the significance and the guard state to a list of short sentences, ordered by importance (the summary shows the first ones):

1. Deflated Sharpe below 95%: "after N attempts on this data, the chance that the true Sharpe is above zero is X%".
2. Fewer than 30 round trips (as in F10).
3. Removing the outlier trades turns the net profit negative: "the profit comes from K outlier trade(s); without them the net is −Y".
4. The largest win is more than 50% of the gross profit.
5. t-statistic below 2 with at least 30 trips: "the average trade is not clearly different from zero (t = 1.3)".
6. The F10 warnings (gaps, rejected orders, ambiguous candles, open position).
7. Holdout off: "not validated on unseen data" (as now). Holdout on and not yet checked: "not yet checked on the holdout; call validate_on_holdout".

## Files

```
backend/src/papertrading/domain/metrics/significance.py
backend/src/papertrading/domain/guard/__init__.py
backend/src/papertrading/domain/guard/holdout.py        # cutoff from the stored range; clip a request
backend/src/papertrading/domain/guard/warnings.py
backend/src/papertrading/application/ports.py           # + GuardStore (attempts, epochs, holdout settings, cutoffs, holdout looks)
backend/src/papertrading/application/guard.py           # record attempt, count, holdout clip, SetHoldout, ResetAttempts
backend/src/papertrading/application/validate_holdout.py   # U9
backend/src/papertrading/application/run_backtest.py    # clip, record the attempt, significance, warnings
backend/src/papertrading/application/strategies.py      # validate_strategy respects the cutoff
backend/src/papertrading/adapters/outbound/storage/guard_store.py   # SQLite, migration 2
backend/src/papertrading/adapters/outbound/storage/memory.py
backend/src/papertrading/adapters/inbound/mcp/tools.py  # + validate_on_holdout; summary line; get_guide shows the holdout state
backend/src/papertrading/adapters/inbound/mcp/formatters.py
backend/src/papertrading/config.py                      # holdout_pct initial value
backend/tests/domain/metrics/test_significance.py
backend/tests/domain/guard/test_holdout.py
backend/tests/domain/guard/test_warnings.py
backend/tests/application/test_guard.py
backend/tests/adapters/test_mcp_guard_tools.py
```

## Interfaces

- **Metrics** gains `sharpe_per_period`, `skew`, `kurtosis`, `psr`, `deflated_sharpe`, `attempts`, `t_stat`, `return_ci_low_pct`, `return_ci_high_pct`. The two that need the attempts (`deflated_sharpe`, `attempts`) are filled by the application after `compute_metrics`.
- **Backtest summary** gains one line within the 15: `deflated Sharpe 41% (12 attempts); t 1.3; 95% interval -18.2%..+9.1%`. `compare_runs` gains rows for the deflated Sharpe and the attempts. `list_runs` can sort by `deflated_sharpe`.
- **`validate_on_holdout`** (MCP, 10 tools in total) takes `run_id`. The result has at most 15 lines: the holdout period and candles; in-sample against holdout (total return and buy and hold, max drawdown, Sharpe, round trips, win rate); the look count; and warnings. With the holdout off it gives `holdout_off` with the hint "the person can set a holdout share in the app settings". The holdout run is saved as a run with `kind = holdout` and a link to its source run.
- **`get_guide`** adds one line: `holdout: off` or `holdout: 20%, data from 2026-10-14 on is hidden for BTCUSDT 1h`.

## Tasks

1. Builder: domain statistics and guard (with tests against known values), stores, use cases and tools.
2. Tester: check the numbers against an independent calculation, and try to see the holdout through the tools.
3. Lead: LLM regression on the local model with a holdout of 20%.

## Acceptance criteria

- **AC1** Statistics match independent values. PSR and DSR match a hand calculation from the paper's formulas for a fixed series, to 1e-6. The t-statistic matches `statistics`. The bootstrap is repeatable. A constant series gives `None`, not NaN.
- **AC2** Attempts: the same run twice counts 1; a parameter change adds 1; a rename of the strategy adds nothing; a run on a non-overlapping period does not count; a reset starts from 1 again and keeps the old rows.
- **AC3** The deflated Sharpe goes down as attempts go up for the same result (monotonic in N).
- **AC4** Holdout: with 20%, the cutoff is frozen at the first use; `run_backtest` ends at the cutoff with a note; a period entirely after it gives `holdout_period`; `validate_strategy` never sees candles after it; later downloads do not move it; changing the share clears it.
- **AC5** `validate_on_holdout` uses the exact code, parameters and settings of the source run, shows both periods, counts the looks, and warns from the second look on. Holdout off gives `holdout_off`.
- **AC6** Warnings: each rule has a test that triggers it, the order is as listed, and the summary stays within 15 lines and 1,500 characters with all the warnings at once.
- **AC7** The migration from the F11 schema keeps existing runs (a test opens an F11-version database).
- **AC8** All gates are clean. The domain has no SciPy or NumPy imports, and the architecture test still passes.

## Progress

- 2026-12-07: spec written. Builder started.
- 2026-12-07: built. 734 tests pass. Builder choices, accepted by the lead:
  - An attempt's identity includes the period.
  - The attempt count and DSR are stored when a run finishes.
  - The first use downloads up to now before freezing the cutoff.
  - The clip note is a warning.
  - Sharpe uses the sample standard deviation; skew and kurtosis use population moments.
  - The lead fixed "1 attempts".
- Tester (20 tests): statistics match an independent calculation to 1e-6 (no SciPy, own formulas). There is no holdout leak through any of the 10 tools, including after new downloads, and no tool can change the holdout or reset attempts. Whitespace-only code changes count as a new attempt; kept, as the stricter choice.
- Lead LLM regression found two bugs:
  1. The t-statistic warning fired for t = -3.5 ("not clearly different from zero"); it now uses |t| < 2.
  2. The first regression ran without a holdout: `conftest.py` clears `PT_*`. The harness now takes `LLM_TEST_HOLDOUT_PCT`.
- Rerun with 20%: the run was clipped, and the model offered `validate_on_holdout`. It still said "the last 90 days" for a shortened period, so the summary's period line now says "(end shortened by the holdout)". Done.

## Result

**Finished:** 2026-12-07.

**How to test it:**

```
uv run pytest backend/tests/domain/metrics/test_significance.py backend/tests/domain/guard backend/tests/application/test_guard.py backend/tests/adapters/test_mcp_guard_tools.py backend/tests/adapters/test_f12_tester.py
LLM_TEST_HOLDOUT_PCT=20 uv run pytest -m llm backend/tests/llm -s     # regression with a holdout
```

**How it was tested:**

- Builder tests for AC1 to AC8, plus 20 tester tests.
- PSR, DSR (both variance branches, N = 1, 10, 100), skew, kurtosis and the t-statistic match independent calculations to 1e-6. DSR falls strictly as attempts rise. The bootstrap repeats exactly.
- Attempts: a repeat counts once, and a rename adds nothing. A parameter, seed, capital or code change adds one. A reset keeps the old rows.
- Holdout: frozen at first use and not moved by later downloads. Runs are clipped, and a period inside the holdout gives `holdout_period`. The tester found no leak through `get_run`, `list_runs`, `compare_runs` or `validate_strategy`. `validate_on_holdout` uses the exact source run and warns from the second look on.
- No MCP tool can change the holdout or reset attempts (checked from the tool schemas).
- A database from F11 migrates and keeps its runs.
- LLM regressions passed: without a holdout (488 s, 11 calls; the model recovered from two wrong formats by reading the guide), and with 20% (92 s). Transcript: [transcripts/F12-regression-holdout-2026-12-07.log](transcripts/F12-regression-holdout-2026-12-07.log).
- 755 tests pass; ruff and pyright are clean.

**Known limits and notes:**

- Setting the holdout share and resetting attempts exist only as `GuardService` methods until F13 (REST) and the web app.
- `list_runs` does not show a run's kind (backtest or holdout).
- The deflated Sharpe uses the per-candle Sharpe, so it is not affected by annualisation.
