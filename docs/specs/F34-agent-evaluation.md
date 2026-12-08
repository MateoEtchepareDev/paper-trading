# F34 Agent evaluation and comparing the three modes

Status: **done** (2026-12-08). Requirement: R26 ([agent-mode.md](../agent-mode.md) section 7). Depends on F07, F11, F12 and F31 to F33.

## Goal

Answer the question agent mode exists for: is the model any good? Each decision gets its outcome once the market has moved, and each session gets a report with the same metrics, baselines and warnings as a backtest. Strategy runs, agent sessions and supervisor sessions can then be compared in one table. Everything is deterministic: no model calls.

## Decisions

- **Decision outcomes** (stored per decision, filled in when due, recomputed from candles after a restart):
  - `pnl`: the realised and marked P&L of the fills of the orders this decision placed, for trade sessions; for supervisors, of the children it started. Marked at the price 4 h later, or at the session end if sooner.
  - `move_1h`, `move_4h`: the % close-to-close move of the decision's symbol from the decision time to 1 h and 4 h later.
  - `direction`: +1 for buy, start (trend) and adjust up; −1 for sell, stop and cancel of a buy; 0 for hold. A hold is scored as correct when |move_4h| < 0.5%, the "flat band".
  - `hit_4h`: direction × move_4h > 0 (or the flat-band rule for holds). `null` until 4 h have passed or when the data is missing; never guessed.
  - Filling runs on the existing candle poller ticks for the session's symbols, and on demand when a report is asked for. Outcomes for stopped sessions are filled from stored or fetched candles.
- **Session report** `get_agent_report(agent_id)` (MCP), `GET /api/agents/{id}/report` (REST):
  - forward equity curve of the session (sub-wallet plus open positions, or plus children), sampled per wake timeframe, with the F07 metrics: return, max drawdown, Sharpe, Sortino, Calmar, win rate, profit factor and exposure;
  - decisions: count by action, hit rate at 1 h and 4 h with counts, average confidence, and calibration (hit rate per confidence bucket: below 0.5, 0.5 to 0.75, above 0.75);
  - **baselines** over exactly the session's period and budget:
    - buy-and-hold of its symbols, split equally, with fees;
    - optionally a saved strategy version (`baseline_strategy`), backtested on the candles of that period through the F10 backtest use case;
  - significance (F12): a sign test on the decision hits against 50%, and the session's excess return over buy-and-hold against its daily noise;
  - cost: model calls, tokens in and out, thinking time, refusals by limit;
  - **warnings** in plain words, each with its number:
    - fewer than 30 scored decisions: "N decisions: too few to tell skill from luck";
    - an excess return inside one standard error: "beats buy-and-hold by X%, inside the noise";
    - fewer than 3 days of forward data;
    - any decision outcomes missing data.
- **Compare** `compare_modes(symbol, start, end)` (MCP) and `GET /api/compare/modes`: one table with strategy live runs, trade sessions and supervisor sessions on that symbol whose periods overlap the window. Per row: kind, id, label (strategy, model and prompt version), period, return, max drawdown, Sharpe, decisions and hit rate (agents only), excess over buy-and-hold on that row's own period, and its warnings. Backtests are listed only on request (`include_backtests`) and are labelled as history, never mixed with forward rows.
- **Storage:** migration 10 adds the outcome columns to `agent_decisions` and an `agent_equity` table (session, time, equity) written on each wake and stop.
- The person and the LLM may read reports for every session. No writes.

## Files

```
backend/src/papertrading/domain/agent/evaluation.py          # pure: outcomes, hit rules, calibration, warnings
backend/src/papertrading/application/agent_reports.py        # filling, reports, baselines, compare
backend/src/papertrading/adapters/outbound/storage/{agent_store,database}.py   # migration 10
backend/src/papertrading/adapters/inbound/mcp/agent_tools.py, rest/routes/{agents,compare}.py
backend/src/papertrading/guide/strategy_guide.md             # "Judging an agent" section
backend/tests/... test_f34_*
```

## Tasks

1. Builder: everything above, with tests on hand-computed numbers.
2. Tester: outcome correctness on hand-built fills and candles, baseline parity with a backtest of the same period, warnings, restart refill, compare filters.

## Acceptance criteria

- **AC1** Outcomes on a hand-built case:
  - two buys, a sell and two holds with fills and candles written out in the test;
  - `pnl`, `move_1h`, `move_4h` and `hit_4h` equal hand-computed values to the cent and basis point;
  - holds use the flat band;
  - a supervisor `start` decision gets its child's P&L.
- **AC2** Outcomes are `null` until due and when candles are missing, never guessed; after a restart, missing outcomes fill from stored candles exactly once.
- **AC3** Report metrics:
  - the equity metrics equal F07's functions on the same curve;
  - the hit rates and calibration buckets match hand counts;
  - the cost totals match the journal.
- **AC4** Baselines:
  - buy-and-hold equals a hand computation with fees;
  - the strategy baseline equals a separate F10 backtest of the same version, period and budget, metric for metric.
- **AC5** Warnings appear at their thresholds (29 against 30 decisions, 2.9 against 3 days, inside against outside the noise) with the numbers in the text.
- **AC6** Compare: only overlapping periods and the asked symbol; three kinds in one table; backtests only with `include_backtests` and labelled `history`.
- **AC7** MCP and REST return the same report. REST keeps host and origin checks. Gates are clean.

## Progress

- 2026-12-08: spec written.
- 2026-12-08: built. 1,559 tests pass; migration 10; ruff and pyright are clean. Accepted deviations:
  - `agent_equity` already existed (migration 9), so migration 10 adds only the outcome columns;
  - `switch` counts as direction +1 and `retune` as 0;
  - the strategy baseline runs on the first symbol only;
  - the noise is one standard error of daily equity returns;
  - baseline backtests are not saved and are not F12 attempts;
  - the report label has no prompt version, which each decision stores.
  Tester started.
- Tester: 10 tests, **no bugs**. Every number was hand-computed:
  - fills with fees (buy pnl 1.938, partial sell 0.495);
  - holds inside and outside the flat band;
  - null outcomes when not yet due or a candle is missing (`move_1h` is still filled when due);
  - restart refills exactly once;
  - calibration buckets at 0.49, 0.5, 0.75 and 0.76;
  - sign test p = 0.625;
  - two-symbol buy-and-hold 199.42047;
  - every warning at its threshold;
  - compare periods are half-open (a session ending exactly at the window start is excluded);
  - report and compare write nothing beyond the allowed outcome fill.
  Noted: `_close` checks closure against the app clock rather than the filler's `now`; equivalent in production, kept.
- Gates: 1,569 tests pass; ruff and pyright are clean. Done.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest backend/tests/domain/agent/test_f34_evaluation.py backend/tests/application/test_f34_outcomes.py backend/tests/application/test_f34_report.py backend/tests/application/test_f34_modes.py backend/tests/application/test_f34_tester_eval.py backend/tests/adapters/test_f34_tester.py
```

Manual check: after a session has run for some hours, call `get_agent_report(agent_id)` (MCP) or `GET /api/agents/{id}/report`, and `compare_modes(symbol, start, end)` or `GET /api/compare/modes`.

**How it was tested:**

- Outcomes against hand arithmetic, with fees, partial fills, cancels and holds.
- Null when not due or when data is missing, and filled once after a restart.
- Report metrics equal F07's functions.
- Calibration and sign test checked by hand.
- Buy-and-hold by hand; the strategy baseline equal to a separate F10 backtest, and never saved or counted as an attempt.
- Warnings at their thresholds.
- Compare overlap, symbol and kind filters, with history rows labelled.
- MCP and REST give identical results.
- No model calls: everything is deterministic.

**Known limits and notes:**

- The strategy baseline uses the first symbol only.
- The report label has no prompt version (each decision has it).
- Overlap is half-open: [start, end).
- Outcome prices use 1m closes.

