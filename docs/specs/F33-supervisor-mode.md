# F33 Supervisor mode

Status: in progress. Requirement: R27 ([agent-mode.md](../agent-mode.md) section 8). Depends on F16, F31 and F32.

## Goal

A second kind of agent session: instead of placing orders, the LLM picks which tested strategy runs, with which parameters, and when to switch. It starts and stops live runs (child runs) funded from its own sub-wallet. This is the safer mode for slow models and long horizons: the strategies trade every candle; the model only reasons every few hours.

## Decisions

- **Kind:** `start_agent(..., kind="supervise")`; the F31/F32 sessions are `kind="trade"` (default). Same session id format, sub-wallet `agent:<id>`, journal, wake-ups, drivers (external and built-in), pause and resume.
- **Allowed strategies,** fixed at start and listed in the session:
  - each entry is a saved strategy version (name and version, never code) with parameter ranges: a number range `{min, max}` or a list of choices per parameter; parameters not listed stay at the version's saved defaults;
  - **qualification** at start: a finished backtest of that exact version on one of the session's symbols with no guard warnings, and, when the holdout is on (F18), a passed holdout. Otherwise `strategy_not_qualified` with the missing piece in the hint;
  - at least 1, at most 5 entries. Changing the list later is person only (`PUT /api/agents/{id}/strategies`, admin), journaled like a loosened limit.
- **Child runs** are ordinary live runs (F16) with a parent:
  - `LiveControl.start` takes a funding wallet: spot (default, unchanged) or `agent:<id>`. The reservation and the release go to that wallet, and the ledger rows say so. The run record stores `parent_agent_id`;
  - quote only, taken from the session's free balance; base funding is refused for child runs;
  - at most `max_children` running at a time (default 2, 1 to 5);
  - the child's own risk stops (F16) are allowed and recommended; when absent, the session's total loss limit still applies through the parent;
  - recovery: children recover as live runs already do; the parent link is persisted.
- **Supervisor tools.** In MCP they extend the existing tools with `agent_id`, scoped to that session:
  - `start_live(..., agent_id)`: strategy must be allowed, parameters inside the ranges, symbol one of the session's, quote at most the session's free balance;
  - `stop_live(run_id, close, agent_id)`: only its own children;
  - `get_live(run_id)` and `list_live(agent_id=...)` show the parent;
  - `list_runs` and `get_run` (backtests) stay read-only and unchanged.
  The built-in driver's supervisor tool set: `get_briefing`, `get_children`, `start_child(strategy, version, params, quote, stops?)`, `stop_child(run_id, close)`, `get_backtest(strategy, version)` (summary of the qualifying backtest) and `decide`.
- **Decide actions** for supervisors: `start`, `stop`, `switch` (stop one, start another), `retune` (stop and start the same strategy with new parameters, never hot-swapping) and `hold`. Child starts and stops since the last decision are linked to it, like orders.
- **Limits** (pure policy, extending `domain/agent/limits.py`, code `agent_limit`, refusals journaled as in F31):
  - `min_run_hours` (default 4, 1 to 24): the supervisor cannot stop a child younger than this. The child's own risk stops and the person can always stop it;
  - `max_starts_per_day` (default 4, 1 to 24, rolling 24 h): bounds churn;
  - `max_children`, as above;
  - **loss:** the session's daily and total loss limits are measured on session equity = free sub-wallet balance + current value of every child. A daily-loss breach pauses the session (children keep running with their own stops); a total-loss breach stops every child with close and pauses the session;
  - order-level limits (size, band, orders per hour, spacing) do not apply to supervisors, since they place no orders.
- **Wake-ups:** the wake timeframe defaults to 4h. Extra triggers: a child stopped (any reason, including its risk stop) or failed. They merge with the candle trigger as in F31.
- **Session briefing** for supervisors (budget as F31): the allowed strategies with their qualifying backtest summary (return, max drawdown, Sharpe, trades, period) and ranges; each child with strategy, version, parameters, age, "can stop after" time, P&L, drawdown, trades and last signal; plus the session limits and equity. The market part is the F30 briefing.
- **Stop the session:** `stop_agent(close=...)` stops every child (with the same close choice), returns their funds to the sub-wallet, then the sub-wallet to spot, in one unit as F31.
- **Surfaces:** `get_agent` shows kind, allowed strategies and children. REST session routes do the same; the person's stop of a child is the existing live stop. The web page is F35.

## Files

```
backend/src/papertrading/domain/agent/{session,limits,session_briefing}.py   # kind, supervisor limits, briefing block
backend/src/papertrading/application/{agents,agent_run,agent_runner,live_control}.py
backend/src/papertrading/application/supervisor.py                           # qualification, child start/stop under limits
backend/src/papertrading/adapters/outbound/storage/{agent_store,live_store,database}.py   # migration 9
backend/src/papertrading/adapters/inbound/mcp/{agent_tools,live_tools}.py
backend/src/papertrading/adapters/inbound/rest/routes/{agents,live}.py
backend/src/papertrading/agent_prompts/supervise_v1.md
backend/src/papertrading/guide/strategy_guide.md                             # Supervisor section
backend/tests/... test_f33_* ; backend/tests/llm/test_supervisor_scenario.py (AC8)
```

## Tasks

1. Builder: everything above, with ScriptedModel and external-driver tests.
2. Tester: money reconciliation across children, limits at their boundaries, crash points, scoping.

## Acceptance criteria

- **AC1** Qualification: a version without a backtest, with guard warnings, or failing the holdout is refused with `strategy_not_qualified` and a hint; a qualified one is accepted. Code can never be passed.
- **AC2** Child runs: funded from `agent:<id>`, never from spot; spot changes only at session start and stop. With 2 children, a manual spot trade and another agent session on the same symbol, every ledger reconciles and nets to 0 after stop with close.
- **AC3** Scoping: a supervisor cannot stop another session's child or a person's run, cannot start a disallowed strategy or version, parameters outside the ranges, another symbol, base funding, or more than its free balance. Each refusal names the limit.
- **AC4** Limits at the boundary: `min_run_hours` (refused 1 s before, allowed at the mark; the child's risk stop and the person stop it anytime), `max_starts_per_day` rolling, `max_children`. Daily loss pauses with children running; total loss stops all children with close and pauses. Equity includes children.
- **AC5** Wake-ups: a child's risk stop wakes the supervisor once; triggers merge; recovery after a restart keeps children running and linked, with no catch-up.
- **AC6** Crash safety: a crash between a child's reservation and its record, and during the session stop, leaves no half state; the journal links each child start and stop exactly once.
- **AC7** Built-in driver with ScriptedModel: `start_child`, `switch` and `retune` journaled with links; refusals returned with hints; the supervisor prompt `supervise_v1` is used.
- **AC8** LLM test (qwen3.5:27b, run by the lead, in process with a scripted test market and a fake clock): two qualified strategies, a trend follower and a mean reverter, backtested on the scripted data. Phase 1 is a strong uptrend, phase 2 a sideways range. The built-in supervisor wakes every 4h of fake time. Pass, in 2 of 3 attempts: it starts a child in phase 1; within 3 wakes after the regime change (and after `min_run_hours`), it switches to the mean reverter or stops the trend follower with a reasoning that cites the changed market; no limit broken; ledgers net to 0 after stop with close. The journal is written to `last_run.log`.

## Progress

- 2026-12-08: spec written.

## Result

_Not finished._
