# F31 Agent sessions, hard limits and decision journal (external drivers)

Status: **done** (2026-12-08). Requirements: R23, R25, R26 ([agent-mode.md](../agent-mode.md) sections 3, 6, 7, 10 and 11). Depends on F15, F16, F17 and F30.

## Goal

An LLM can trade by itself through MCP inside an **agent session**:
- its own reserved budget;
- 1 to 3 symbols;
- hard limits enforced by the app;
- a journal of every decision.

This feature builds the session, limits and journal with the **external driver** only: Claude Code, the LLM test harness or a script reads the briefing, trades with `agent_id`, and records each decision. The built-in runner, where the app calls the model itself, comes in F32 and reuses all of this.

## Decisions

- **Session** (agent-mode.md section 3):
  - Id `A-` plus 8 hex characters. Kind `trade` only (supervisor is F33). Driver `external` only (F32 adds `builtin`).
  - Config:
    - symbols (1 to 3, spot, trading);
    - wake timeframe (1m, 5m, 15m (default), 1h, 4h or 1d);
    - budget `quote` (and optional `base` per symbol);
    - instructions (at most 2,000 characters, stored as written);
    - limits (section 6, tighter than the defaults only when the LLM starts it);
    - F16 risk stops (`stop_loss_pct`, `take_profit_pct`, `stop_below` and `stop_above` per symbol).
  - States: `starting`, `running`, `paused` (reason: `person`, `llm`, `daily_loss`, `limit_hits`, `driver_silent` or `caps`), `stopped` and `failed`. Every change writes an F17 event.
  - Funds are reserved from spot into the sub-wallet `agent:<id>`, exactly like F16 (`live:<id>`): one transaction, ledger rows, released on stop. The row is written as `starting` first, then reserve plus `running` in one transaction, and recovery settles `starting` (the F16 lessons).
  - The total of live runs and agent sessions is limited by `max_live_runs`, plus a separate `max_agents`, default 2, which is person-only.
  - Stop cancels the session's open orders and releases its funds; `close=true` market-sells its base first, in the same transaction pattern as F16's risk stops.
  - Pause keeps the orders and funds but refuses new orders. Resume needs the person, or the LLM for `llm` and `driver_silent` pauses; `daily_loss` resumes by itself at 00:00 UTC.
- **Orders:**
  - `place_order`, `cancel_order` and `get_orders` take an optional `agent_id`. With it, the order belongs to the session's account (`agent:<id>`), is matched by the live book matcher like `live:<id>` orders, has source `agent`, and goes through the limits.
  - Without `agent_id`, behaviour is unchanged.
  - An agent order can never draw on spot or another sub-wallet.
- **Hard limits** (agent-mode.md section 6): a pure domain policy, `domain/agent/limits.py`. It takes `check(intent, session state, market) -> Allowed | Refused(code="agent_limit", limit, current, allowed, hint)`.
  - Defaults:
    - order types: the full spot list;
    - maximum position: 60% of budget per symbol, by market value after the fill;
    - maximum order size: 30% of budget;
    - orders per hour: 6 (rolling 60 minutes; cancels are free);
    - time between orders: 60 s;
    - open orders: 5;
    - price sanity: within ±5% of last for limit and stop prices;
    - daily loss: 5% of start equity, which pauses until 00:00 UTC;
    - total loss: the F16 `stop_loss_pct`, default 20%, which stops and sells;
    - fresh data: refused while the stream is stale or matching is paused;
    - limit hits: 5 refusals in an hour pause the session.
  - Equity uses the F16 marking (base at the last trade price).
  - Only the person (admin) can loosen a limit after start, through `PUT /api/agents/{id}/limits`. The LLM can only tighten, through `start_agent` or `stop_agent(action="tighten")`.
  - Every refusal is written to the journal of the current decision, or to a standalone journal row if none is open.
- **Decision journal** (agent-mode.md section 7): table `agent_decisions`, written in one transaction with what it records.
  - Columns:
    - id, agent_id, time, trigger (`wake`, `event` or `manual`), briefing hash and compressed text (when the driver read one through `get_briefing(agent_id)`), driver, model (free text from the driver);
    - action (`buy`, `sell`, `hold`, `cancel` or `adjust`), reasoning (at most 600 characters), confidence (0 to 1), next check;
    - ids of orders placed and cancelled, refusals, tokens in and out (optional), latency (optional);
    - outcome fields reserved for F34.
  - `log_decision` links the orders placed with `agent_id` since the previous decision automatically, so the driver does not have to list them.
- **Wake-ups for external drivers** (agent-mode.md section 10):
  - At each wake-timeframe close, and on the session's own fills, expiries, risk stops and price alerts on its symbols, the app writes an `agent_wake` event (F17 feed, SSE and the webhook if that kind notifies) with the session id and trigger.
  - Triggers merge while the previous wake has no decision yet.
  - If 3 wake-ups in a row get no `log_decision`, a `driver_silent` warning is written. After 6, the session is paused with reason `driver_silent`, unless the session was started with `silent_pause=false`.
- **Briefing for sessions:** `get_briefing(agent_id=...)` adds what F30 left out:
  - the header with session id and wake number;
  - the account from the sub-wallet, not spot;
  - the position, average entry and unrealised P&L per symbol;
  - the limits line (orders left this hour, loss left today, position used against maximum);
  - "since last wake" (fills and events);
  - the last 3 decisions (action and the first 100 characters of reasoning).

  The 2,500-token budget still holds, and the limits line is never cut.
- **Recovery:**
  - After a restart or sleep, sessions resume `running` (or stay paused).
  - Missed wake-ups are not replayed. One `gap` event says how long the gap was.
  - Resting orders kept matching through the F14 matcher's recovery rules.
  - The daily loss window and the hourly order count are rebuilt from the stored orders and ledger.
- **MCP tools (27 in total):**
  - `start_agent(symbols, quote, timeframe?, instructions?, limits?, stops?, silent_pause?)` returns the session summary.
  - `get_agent(agent_id?, journal=5)`: without an id, a list of sessions; with an id, status, equity and P&L, limits headroom, and the last N decisions.
  - `stop_agent(agent_id, action="stop"|"pause"|"resume"|"tighten", close?, limits?)`.
  - `log_decision(agent_id, action, reasoning, confidence?, next_check?, model?, tokens_in?, tokens_out?)`.
  - All return short summaries (principle 4), and `get_guide` gets an Agents section with a 6-line external driver loop example.
- **REST:**
  - `GET` and `POST /api/agents`, `GET /api/agents/{id}`, `/journal` (paged), `/equity` and `/orders`;
  - `POST /api/agents/{id}/stop`, `/pause`, `/resume` and `/decisions`;
  - `PUT /api/agents/{id}/limits` (admin, to loosen) and `PUT /api/settings/max-agents` (admin).
  - Everything goes through the host and origin checks.

## Files

```
backend/src/papertrading/domain/agent/{session,limits,journal}.py     # pure: states, limit policy, journal entry rules
backend/src/papertrading/application/agents.py                     # sessions: start, stop, pause, resume, tighten, wake scheduler, recovery
backend/src/papertrading/application/{trading,live_matching,briefing,recovery}.py   # agent_id orders, session briefing
backend/src/papertrading/adapters/outbound/storage/agent_store.py  # migration 7: agent_sessions, agent_decisions
backend/src/papertrading/adapters/inbound/mcp/agent_tools.py       # + start_agent, get_agent, stop_agent, log_decision
backend/src/papertrading/adapters/inbound/rest/routes/agents.py
backend/tests/domain/agent/test_limits.py, application/test_f31_agents.py, adapters/test_f31_mcp.py, adapters/rest/test_f31_rest.py
backend/tests/llm/test_agent_external_scenario.py   # AC10
```

## Tasks

1. Builder: session lifecycle, limits, agent orders, journal, wake events, session briefing, recovery, tools and routes, with tests.
2. Tester: money and isolation under concurrency and crashes, each limit at its boundary, journal exactly-once, recovery after a sleep.

## Acceptance criteria

- **AC1** Lifecycle:
  - start reserves exactly the budget (ledger rows);
  - stop releases everything, and stop with close sells first;
  - pause and resume follow the rules per reason;
  - a crash at each step leaves a fully started or fully settled session (F16 crash tests reused);
  - the limits `max_agents` and `max_live_runs` hold.
- **AC2** Isolation: agent orders draw only on `agent:<id>`; spot is never touched by them; two sessions and manual spot trading on the same symbol reconcile exactly; every sub-wallet ledger nets to zero after stop.
- **AC3** Each limit refuses at its boundary (just inside passes, just outside refuses) with code `agent_limit`, the numbers and a hint. Daily loss pauses and resumes at 00:00 UTC on a fake clock. Total loss stops and sells. 5 refusals in an hour pause the session.
- **AC4** Only the person loosens: the LLM's `tighten` can only lower limits, `PUT .../limits` without admin gives 401, and loosening as admin works and is journaled.
- **AC5** Journal: `log_decision` links the orders placed since the last decision. Refusals are recorded. Entries are written exactly once across crashes. The briefing text and hash are stored when `get_briefing(agent_id)` was read. Reasoning over 600 characters is refused with a hint.
- **AC6** Wake-ups: one `agent_wake` per close and per own event, merged while waiting. `driver_silent` comes after 3, and a pause after 6. Nothing is replayed after a 3-hour sleep: one gap event, and the hourly and daily windows are rebuilt correctly.
- **AC7** Session briefing: the sub-wallet account, position, unrealised P&L, the limits line (never cut), "since last wake" and the last 3 decisions, all within the budget. The values equal `get_agent`.
- **AC8** MCP and REST: 27 tools; the summaries are short (`get_agent` under 25 lines); errors carry codes and hints; the REST shapes match; host and origin checks apply.
- **AC9** All gates are clean. The architecture test passes (the limits are pure domain code).
- **AC10** LLM test (local qwen3.5:27b, run by the lead):
  - The prompt: "Start an agent session on BTCUSDT with 200 USDT and a 3% daily loss limit, read its briefing, decide whether to buy, hold or place a limit order, do it, and log your decision with your reasoning."
  - Pass:
    - exactly one running session with 200 USDT reserved and a daily loss of 3;
    - at least one `log_decision` with reasoning;
    - any order the model placed belongs to `agent:<id>` and respects the limits;
    - spot is unchanged except for the reservation.
  - Three attempts.

## Progress

- 2026-12-08: spec written. Builder started.
- 2026-12-08: built. 1,291 tests pass; 27 MCP tools; migration 7. Accepted deviations:
  - the budget is quote-only;
  - stops are per-symbol maps;
  - `stop_loss_pct` is the total-loss limit;
  - the briefing text is stored uncompressed;
  - the pending wake state is not persisted.
  To check or fix:
  - wakes on price alerts are missing;
  - untested by the builder: two concurrent sessions, ledger netting, crash exactly-once for the journal, the pause/resume matrix, refusal journaling, wake merging, host and origin on the new routes.
- Tester started (focused on the untested parts). The lead started the AC10 LLM test.
- AC10 passed on the first attempt (49 s, 4 calls).
  - The model ran `start_agent` (200 USDT, daily loss 3%), `get_briefing`, `get_agent`, then `log_decision`: hold, confidence 0.7. Its reasoning cited the briefing's numbers (below the 1h EMA200 by 7.6%, RSI 47.5 to 53.7, negative 1h MACD, more asks, $6 of loss room).
  - Finding: it called `get_briefing` **without** `agent_id`, so it read the spot account and the decision has no stored briefing. To fix: the `start_agent` result and the tool descriptions point to `get_briefing(agent_id=...)`.
  - Transcript: [transcripts/F31-agent-external-2026-12-08.log](transcripts/F31-agent-external-2026-12-08.log).
- Tester (37 tests, 6 failed). Passed:
  - money with two sessions, a live run and manual spot trades (each sub-wallet nets to 0, spot is untouched by agent fills);
  - crashes in stop-with-close, `log_decision` and refusal writes (never half, exactly once);
  - the pause and resume matrix;
  - every limit at its boundary through MCP;
  - wake merging, the 3-hour sleep and the rebuilt hourly window;
  - `driver_silent` 3 and 6;
  - the briefing hash stored with the next decision;
  - host and origin on all agent routes.
  Bugs:
  - A: stop prices were not band-checked;
  - B and C: own market fills and IOC expiries did not wake;
  - D: the session briefing went over budget at 300 tokens;
  - E: agent domain errors returned HTTP 500.
  Confirmed missing: wakes on price alerts.
- Fix round 1 (lead decisions):
  - band-check every price of an order;
  - queue own events during placement and wake after the commit;
  - shrink the session block first and keep the limits and account lines;
  - map agent error codes to 400, 404 or 409, with unmapped domain errors as 400;
  - wake on price alerts;
  - point the model to `get_briefing(agent_id)`;
  - name the limit in refusals;
  - journal the admin loosen.
  The pause reason `caps` stays unused until F32.
- Fix round 1 done. All 6 failing tester tests pass with their original assertions.
  - Every price of an order is band-checked.
  - Own fills and expiries during placement wake in the same transaction.
  - The session block shrinks first, so 300 tokens fit.
  - Agent errors map to 400, 404 or 409.
  - Price alerts wake sessions.
  - Guidance points the model to `get_briefing(agent_id)`.
  - Refusals name the limit, and the admin loosen is journaled.
- Lead:
  - Alert fire listeners are isolated, so a failing session cannot break alerts; a test fires a real alert through two listeners, one of them broken.
  - The `log_decision` description asks for "2 to 4 short sentences".
- AC10 rerun passed (49 s). The model now used `get_briefing(agent_id=...)`, so the briefing is stored with the decision. Its first reasoning was over 600 characters and was refused with the hint; it retried shorter. That led to the clearer description.
- 1,339 tests pass; ruff and pyright are clean. Done.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest backend/tests/domain/agent backend/tests/application/test_f31_agents.py backend/tests/application/test_f31_tester.py backend/tests/adapters/test_f31_mcp.py backend/tests/adapters/rest/test_f31_rest.py backend/tests/adapters/rest/test_f31_tester_rest.py backend/tests/adapters/rest/test_f31_errors.py
uv run pytest -m llm -s backend/tests/llm/test_agent_external_scenario.py   # the local model runs a session through MCP
```

Manual check with any MCP client: `start_agent` (BTCUSDT, 200), then `get_briefing(agent_id=...)`, `place_order(..., agent_id=...)` and `log_decision`, then `get_agent` and `stop_agent(close=true)`. `get_wallet` shows spot unchanged apart from the reservation while the session runs.

**How it was tested:**

- Money: two agent sessions, a live run and manual spot trades on one symbol reconcile exactly. Each sub-wallet ledger nets to 0, and agent fills never touch spot.
- Crashes in start, stop-with-close, `log_decision` and refusal writes: the session is never half-changed and journal rows are written exactly once.
- Every limit at its boundary through MCP: order size, position at market value, orders per rolling hour, 60 s spacing, open orders, a ±5% band on every price, fresh data, 5 refusals to pause, daily loss to 00:00 UTC, and total loss with a sale. Only the person loosens (401 otherwise), and it is journaled.
- The pause and resume matrix per reason.
- Wake-ups: candle closes, own fills, expiries and price alerts, merged while pending; `driver_silent` at 3 and 6. A 3-hour sleep gives one gap and no replay, and the windows are rebuilt from stored orders.
- The session briefing within budget, with the limits and account lines never cut; the briefing hash is stored with the next decision.
- REST: host and origin checks on all agent routes, and 400/404/409 per error code.
- LLM (qwen3.5:27b): one sentence gave a session with 200 USDT and a 3% daily loss; it read the session briefing and logged a reasoned hold. Transcript: [transcripts/F31-agent-external-2026-12-08.log](transcripts/F31-agent-external-2026-12-08.log).
- 1,339 backend tests; ruff and pyright are clean; 27 MCP tools.

**Known limits and notes:**

- The budget is quote-only.
- The pending wake state is not persisted (a restart gives one gap and a new wake at the next close).
- The pause reason `caps` comes with F32's call and token caps.
- Outcomes per decision (P&L, 1 h and 4 h moves) come with F34.
- The web Agents page is F35.

