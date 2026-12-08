# F23 Bar magnifier

Status: in progress. Requirement: R3 ([design.md](../design.md) "Bar magnifier"). Depends on F06 (candle matcher, `ambiguous_candles`), F10 (backtests) and F22 (sweeps pass settings through).

## Goal

When two exits can both trigger inside one candle (a stop and a target of the same position, or both legs of an OCO), find which was hit first from smaller candles, instead of always assuming the worse outcome. The setting is optional and off by default, as in TradingView.

## Decisions

- **Setting:** `bar_magnifier: bool` (default `false`) in the backtest settings. It is accepted by `run_backtest`, `run_sweep`, `backtest_bot`, REST and the web backtest form, and stored with the run.
  - It is part of the attempt identity, so turning it on is a new attempt.
- **Smaller timeframe:**
  - the next lower supported timeframe with a whole number of candles per run candle: 1h → 1m, 4h → 5m, 1d → 15m, 15m → 1m, 5m → 1m;
  - `1m` runs have none: the setting is accepted and a note says it changed nothing.
  - The map is a constant in `domain/engine/magnifier.py`, chosen to keep at most about 300 small candles per ambiguous candle.
- **Data:**
  - the smaller candles are loaded through the market-data port in the data step (U5 step 2), **only for the ambiguous candles**: a first pass marks them, then one ranged fetch per contiguous block, cached like other candles;
  - when the smaller candles are missing for a period (gaps, or the exchange has no history), that candle falls back to the worse outcome and counts in `magnifier_missing`.
- **Resolution:**
  - walk the small candles of the ambiguous candle in time order, and apply the same trigger rules as the candle matcher to each;
  - the first exit to trigger wins and fills at its trigger price (a stop-market with the gap rule, a limit at its price);
  - if both trigger in the same small candle, the worse outcome is kept and counted in `magnifier_still_ambiguous`.
  - Orders other than the ambiguous pair are not re-simulated: the magnifier only decides which of the pair fills, so a run without ambiguous candles is bit-identical with the setting on or off.
- **No look-ahead:** the strategy still sees only the run's candles. The magnifier changes only fills inside a candle that already started; the tests prove the strategy's inputs are identical.
- **Report:** `ambiguous_candles`, `magnifier_resolved`, `magnifier_missing` and `magnifier_still_ambiguous` in the run's metrics, plus the note "bar magnifier off: N ambiguous candles assumed the worse outcome" when off and N > 0 (the note already exists from F06; keep it, and add the counts when on).
- **Web:** a "Bar magnifier" switch in the backtest form, with a short help text; the counts in the run detail.

## Files

```
backend/src/papertrading/domain/engine/magnifier.py, domain/engine/{step,matcher}.py (hook), application/run_backtest.py (data step)
adapters/inbound/{mcp,rest} (setting), guide (one paragraph)
web: backtest form switch, run detail counts, i18n
backend/tests/... test_f23_*; web/tests/*; web/e2e/f23-magnifier.spec.ts
```

## Acceptance criteria

- **AC1:** an hourly candle where the stop and the target both trigger.
  - Its 1-minute candles reach the target first: with the magnifier on, the target fills.
  - With it off, the stop fills.
  - With the stop first, the stop fills either way.
  - Fill prices and P&L are computed by hand.
- **AC2:** an OCO pair resolved the same way. Both legs inside one minute candle: still ambiguous, the worse leg fills, and it is counted.
- **AC3:**
  - Missing small candles for one ambiguous candle: the worse outcome, `magnifier_missing` = 1.
  - A `1m` run: a note, and no change.
- **AC4:**
  - Only ambiguous candles fetch small candles; the fetch counts are asserted on a fake market port.
  - A run with no ambiguous candles is identical with the setting on or off (same trades and metrics).
- **AC5:**
  - The strategy's inputs (every candle and portfolio view it receives) are identical with the setting on and off.
  - The setting is part of the attempt identity.
  - It passes through sweeps and bot backtests.
- **AC6:**
  - Web: the switch is in the form, and the counts in the run detail equal the API.
  - axe finds 0 violations; no English in Spanish.
- **AC7:** All gates pass.

## Progress

- 2026-12-08: spec written.

## Result

_Not finished._
