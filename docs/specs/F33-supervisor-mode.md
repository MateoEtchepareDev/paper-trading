# F33 Supervisor mode

Status: **done** (2026-12-08). Requirement: R27 ([agent-mode.md](../agent-mode.md) section 8). Depends on F16, F31 and F32.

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
- **AC8** LLM test (qwen3.5:27b, run by the lead, in process with a scripted test market and a fake clock): two qualified strategies, a trend follower and a mean reverter, backtested on the scripted data. Phase 1 is a strong uptrend, phase 2 a sideways range. The built-in supervisor wakes every 4h of fake time. Pass, in 2 of 3 attempts: it starts a child in phase 1; by 3 wakes after the briefing shows the range (a day into phase 2, when the 24h change flattens; an earlier switch also counts), it switches to the mean reverter or stops the trend follower with a reasoning that cites the changed market; no limit broken; ledgers net to 0 after stop with close. The journal is written to `last_run.log`.

## Progress

- 2026-12-08: spec written.
- 2026-12-08: built. 1,460 tests pass; migration 9; ruff and pyright clean. Accepted deviations:
  - a child's timeframe is its qualifying backtest's timeframe;
  - "holdout passed" means the version was checked on the holdout (`holdout_state == "checked"`), because F18 has no pass or fail verdict; the person judges the holdout result;
  - `list_live` is `get_live(agent_id=...)`;
  - a child with no known price makes equity unknown, so no false loss pause.
  The builder wrote no REST or MCP tests; the tester covers them. The lead started the AC8 LLM test and the tester in parallel.
- AC8 run 1 reported `1 passed in 122.73s`, but the lead rejected it: the test does not test AC8.
  - It had 3 wake-ups with no regime change, and the pass criterion was only that a child started.
  - The market was set once per wake with no candle history, so the model's briefing said "Market data is unavailable".
  - The strategies were stubs that buy at a fixed index, and the children made 0 fills in 8 hours.
  - The model started `trend` and held twice, with reasonable reasoning given what it saw.
  - Goes to fix round 1, with a rewrite to AC8 as written.
- Tester: 25 tests, 4 failed. Passed:
  - money across 2 children, a person's run, a manual spot trade and a trade session (all ledgers net 0, with close and without);
  - scoping through MCP and REST;
  - `min_run_hours` at the boundary, the person's stop, and the child's own risk stop waking the supervisor once;
  - daily and total loss;
  - a crash after the reservation, and a restart after a failed stop;
  - qualification and the admin strategy update.
  Bugs:
  - **money:** a failed release during an in-process session stop left the sub-wallet out of step with its ledger, and a retry created 110 USDT. The paper book's rollback does not restore sub-wallets;
  - a base amount with `agent_id` was silently dropped instead of refused;
  - code with `agent_id` was refused as `order_shape`;
  - the rolling start window refused a start at exactly +24 h.
  Notes: MCP error payloads drop `details`; there is dead code in limits.py.
- Fix round 1 sent to the builder, with the AC8 rewrite.
- Fix round 1 done:
  - the paper book's rollback now snapshots and restores every wallet and reservation (test: a failed unit restores every in-memory wallet);
  - base with `agent_id` is refused as `base_funding`;
  - code with `agent_id` is refused as `agent_limit`, limit `strategy`;
  - the start window is (now − 24 h, now];
  - MCP errors carry `details`;
  - the dead code is removed.
  1,487 tests pass. The AC8 harness was rewritten (scripted 1m market with an uptrend then a range; an EMA cross and a Bollinger mean reverter). The lead ran its offline check and rejected it again:
  - the wake timeframe was 1m, so the six wakes fell within minutes and phase 2 never came;
  - the briefing's market block did not match the scripted market (flat closes, prior-day high below the last price, frozen 1h indicators);
  - the child P&L printed unformatted (`-0.0399140615462749999%`).
  Fix round 2 sent, with assertions so that the offline check fails on a broken harness.
- Fix round 2 done:
  - the scripted market serves 60 days of history in UTC-aligned candles and never shows unclosed candles;
  - wakes come from the real 4h trigger, 4h apart;
  - the briefing shows the market in both phases;
  - child P&L has 2 decimals;
  - supervisor loss checks run on every 1m candle, with wakes only on 4h;
  - the offline check asserts the wake spacing, the phase 1 uptrend, the phase 2 range (24h change within ±2% and closes of both signs), the levels and the P&L format.
- Lead:
  - AC8 judged too early: right after the change, the briefing still showed "24h +5%" and rising 4h closes, so no trader could call the range. The test now has 12 wakes (10 in phase 2), and the switch window ends 3 wakes after the range shows, a day in. AC8 is reworded.
  - The builder made supervisors ignore a requested timeframe; reverted to the spec (4h is the default, a request is used as given).
  - 1,487 tests pass.
- AC8 real-model run 1 (qwen3.5:27b, 12 wakes × 3 attempts, 4.5 min): **failed, 0 of 3**. Transcript: [transcripts/F33-supervisor-run1-failed-2026-12-08.log](transcripts/F33-supervisor-run1-failed-2026-12-08.log). The lead reproduced the causes offline with ScriptedModel. Product bugs:
  - the briefing names strategies `mean@1`, but `start_child` refused that form (`missing_argument`);
  - a float `period=50.0` raised a ValueError that ended the whole wake as `internal`;
  - `decide("start")` was accepted after a failed start, giving 12 "start" rows with no child;
  - children made 0 fills (cause still open).
  Harness bugs:
  - the mean reverter's qualifying backtest used the future range phase (look-ahead), making it look better (10.5% against 3.1%), so the model reasonably picked it in the uptrend;
  - the judge counted wake 2 as phase 2.
  The model's reasoning was coherent with what it was shown. Fix round 3 sent.
- Fix round 3 done. Product fixes:
  - `start_child` accepts `name@version`, and the version is optional when only one is allowed;
  - integral floats are accepted for integer parameters, and other odd values are refused with a hint;
  - no tool argument can crash a wake (an odd-type sweep over every supervisor and trade tool);
  - `decide` start, switch, retune and stop are refused unless the matching child start or stop happened in the wake;
  - parameters are normalised before they reach the strategy.
  Harness fixes:
  - no look-ahead;
  - Sharpe and trades are computed;
  - the judge counts wake 2 as phase 1;
  - the journal records tool calls, refusals and the market lines.
- Lead: the honest backtests were still unusable, because the strategies traded every 1m candle against a 144-minute wave. The mean reverter compounded to +25,588%, and the trend follower lost 38% to fees in the uptrend but made +408% on the range. The lead changed the harness:
  - children and backtests run on 1h candles with the 0.1% spot fee;
  - the range is a one-day ±2% wave;
  - the Bollinger period range is 10 to 50;
  - an open position at the end counts as a trade.
  Result:
  | | Uptrend | Range |
  |---|---|---|
  | Trend follower | +80% | −25% |
  | Mean reverter | 0% | +9% |
  The briefing shows trend +80.02% and mean +9.02%. 1,521 tests pass; ruff and pyright are clean. AC8 run 2 started.
- AC8 run 2: **failed, 0 of 3** ([transcript](transcripts/F33-supervisor-run2-failed-2026-12-08.log)). The model now chose correctly in phase 1: all 3 attempts started `trend@2` (fast 5, slow 25) on the uptrend. It then held for 44 hours. The child had 0 fills, because the model gave `quote=0.001` and `quote=0.1` USDT, below BTCUSDT's minimum order value. So the child P&L stayed at 0% through the range and nothing showed the trend follower failing, although the 4h closes showed the range (`-1.7 -1.7 +0.0 +1.8 +1.7 +0.0 -1.7`). Product fix by the lead:
  - `start_child` refuses a quote below the symbol's minimum order value (limit `min_quote`), with a hint naming the currency and the free balance;
  - the tool description says what `quote` is.
  1,522 tests pass. Run 3 started.
- AC8 run 3: **failed, 0 of 3** ([transcript](transcripts/F33-supervisor-run3-failed-2026-12-08.log)), but the model's holds were correct. With the model's parameters (fast 10, slow 40), the trend follower bought once and held through the range. Its P&L only swung with the daily wave (+0.9, +3.0, +3.1, +1.3, −0.5% and repeat), so "performing well, hold" was true: a range that does not hurt the running child cannot test a switch. A real product bug was found: the child line said "can stop after 08:00 UTC" with no date, and at the 00:00 and 04:00 wakes the model read it as still ahead ("cannot be stopped yet") after 20 hours. Lead fixes:
  - the line says "can stop now" or "can stop in N h", tested at the late wakes of the offline run;
  - phase 2 is a −2%/4h downtrend, where a long trend follower loses, so stopping or switching is clearly right;
  - the judge window ends 3 wakes after the downtrend is plain (8 h in);
  - the offline checks read red 4h closes from 8 h in and a 24h change ≤ −4% a day in;
  - the scripted judge story stops the trend follower at wake 6.
  1,522 tests pass. Run 4 is the last run of this scenario: whatever it shows is recorded, since how well a model switches is what F34's evaluation measures over time.
- AC8 run 4: **passed, 2 of 3** (`1 passed in 538.91s`). [Transcript](transcripts/F33-supervisor-run4-passed-2026-12-08.log).
  - In all 3 attempts the model started `trend@2` with 250 to 300 USDT in the uptrend.
  - Attempt 1 failed: the model held through a −3.6% drawdown for 44 hours, citing "mixed signals".
  - Attempt 2 passed: it stopped the trend follower at −6.3% ("bearish momentum"), then restarted it with new parameters and a stop.
  - Attempt 3 passed: it stopped a losing child (−5.96%) and kept a profitable one.
  - The decide guard refused "stop" logged before the stop happened; the model then stopped properly.
  Two more product bugs found and fixed by the lead:
  - stopped children were listed and counted as running, so the model "stopped" them again at later wakes and it counted. Now the briefing lists only running children, plus a short "Stopped children (no action needed)" section, and `stop_child` on a stopped child is refused (`already_stopped`);
  - `take_profit_pct=0.08` (meant as 8%) took profit at 0.08% within 2 hours. Now a child stop below 0.5 is refused with "a percent: 3 means 3%", and the tool description says so.
  Both are covered by an offline test. These fixes came after run 4 and are verified offline only, to spare the shared server.
- Gates: 1,523 tests pass; ruff and pyright are clean; 7 LLM tests collected. Done.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest backend/tests/domain/agent/test_f33_limits.py backend/tests/application/test_f33_supervisor.py backend/tests/application/test_f33_runner.py backend/tests/application/test_f33_tester.py backend/tests/adapters/test_f33_tester_api.py backend/tests/adapters/test_f33_mcp_shapes.py backend/tests/application/test_f33_scenario_offline.py
uv run pytest -m llm -s backend/tests/llm/test_supervisor_scenario.py   # about 9 minutes; journal in backend/tests/llm/last_run.log
```

Manual check: save and backtest a strategy version with no guard warnings. Then `start_agent(kind="supervise", allowed=[...], quote=300)`, and from the agent `start_live(strategy=..., agent_id=...)`. `get_agent` lists the children; spot changes only at session start and stop.

**How it was tested:**

- Money: 2 children, a person's run, a manual spot trade and a trade session on one symbol. Every ledger reconciles and nets to 0, with close and without. A failed release no longer creates funds: the rollback restores every wallet.
- Scoping through MCP and REST: other sessions' children, a person's run, disallowed strategy or version, parameters out of range, another symbol, base funding, quote above the free balance or below the minimum order value, code instead of a strategy, `max_children`.
- Limits at their boundaries:
  - `min_run_hours` to the second;
  - the person's stop and the child's own risk stop at any age;
  - `max_starts_per_day` on a rolling (now − 24 h, now] window;
  - daily loss pauses, total loss stops all children with close.
- Crash points: after a reservation, and during a session stop.
- Qualification: no backtest, guard warnings, or holdout unchecked.
- Built-in driver: an odd-argument sweep over every tool never crashes a wake, and decide is checked against what happened in the wake.
- Real model (qwen3.5:27b), in process on a scripted market and fake clock: a 60-day history, an uptrend, then a −2%/4h downtrend; 1h strategies backtested with fees on past data only; 12 wakes of 4h. It passed 2 of 3 attempts. Three earlier runs failed: they exposed a test that measured nothing, look-ahead backtests, five product bugs (`name@version`, a float argument crashing a wake, a quote below the minimum, a dateless "can stop after" time, stopped children listed as running) and a scenario where holding was right. All transcripts are in [transcripts/](transcripts/).

**Known limits and notes:**

- "Holdout passed" means checked: F18 gives no verdict.
- Fixed in F35: holdout notices are no longer counted as guard warnings (before that, no version qualified while the holdout was off).
- The children's timeframe is the qualifying backtest's.
- The model's switching judgment is imperfect (1 of 3 held a losing child): F34's forward evaluation measures this over time.
- The last fixes (stopped children, percent units) are verified offline, not in a fifth real-model run.
- The web view of supervisors is F35.

