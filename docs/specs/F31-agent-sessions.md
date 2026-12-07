# F31 Agent sessions, hard limits and decision journal (external drivers)

Status: todo. Requirements: R23, R25, R26 ([agent-mode.md](../agent-mode.md) sections 3, 6, 7, 10 and 11). Depends on F15, F16, F17 and F30.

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

- 2026-12-08: spec written.

## Result

_Not finished._
