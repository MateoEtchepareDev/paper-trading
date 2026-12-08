# Agent mode: the LLM trades on live data

Status: **planned** (2026-12-08). Requirements R23 to R28 in [requirements.md](requirements.md). Features F30 to F36 in [status.md](status.md).

## 1. Why

Until now the LLM is a strategy **engineer**: it writes code, backtests it, and the code trades. Agent mode adds the LLM as a **trader**: it wakes up on live data, reasons, and places orders itself. Supervisor mode sits in between: tested strategies trade, and the LLM decides which ones run.

| Mode | Who decides each trade | How it is tested | Cost per decision | Fits |
|---|---|---|---|---|
| Strategy (built, F16) | Code written by the LLM | Backtest, guard, holdout, then live | none | Any timeframe |
| Agent (new) | The LLM, on each wake-up | Forward only, on live paper money | One model call (seconds to a minute) | 15m and slower |
| Supervisor (new) | Code; the LLM picks which strategies run | Strategies backtested; the choices forward only | One model call per few hours | Regime changes |

All three use the same wallets, the live order book matcher, risk stops, events and alerts. The app can compare them on the same live market. No other local tool does that.

## 2. What changes in the problem we solve

- **Evaluation becomes forward-only for agents.** A model cannot be backtested on history it may have read about in training: it would "know" what happened. So agent results come only from live paper trading, after the session starts. The F12 statistics (PSR, t-stat, bootstrap) are applied to forward results, with honest warnings when there are too few decisions.
- **Proof takes longer.** Weeks of forward results, compared with buy-and-hold and with fixed strategies over the same period and budget. The app makes this comparison automatic (F34).
- **Results are not reproducible.** The same market can give different decisions. The decision journal (R26) replaces reproducibility with auditability: for each decision, what the model saw, what it said and what it did.
- **The app now talks to a model** (built-in runner, F32). Principle 8 changes from "no LLM inside the app" to "no model bundled: the user brings their own". The app calls an endpoint the person configures, and strategy mode still needs none.

Nothing built so far is replaced. The research loop (strategy mode) stays the main success test.

## 3. Agent sessions

An agent session is like an F16 live run whose decision-maker is a model instead of code.

- **Id** `A-` plus 8 hex characters. **Kind** `trade` or `supervise`.
- **Budget**: funds reserved from the spot wallet into the sub-wallet `agent:<id>`, exactly as F16 does (one transaction, ledger rows, released on stop). The agent cannot touch any other funds.
- **Symbols**: 1 to 3 spot symbols. **Wake timeframe**: 15m (default), 1m, 5m, 1h, 4h or 1d.
- **Instructions**: the trading brief from the person or the LLM that starts it (up to 2,000 characters), for example "swing trade BTC, trend following, no more than 2 trades a day". The model sees it on every wake-up.
- **Driver**: `builtin` (the app calls the model, F32) or `external` (an outside client such as Claude Code or n8n drives it through MCP, F31 and F36).
- **Limits** (R25, section 6) and **risk stops** (F16: loss %, take profit, stop below, stop above).
- **States**: `starting`, `running`, `paused` (by a limit, the person, or model failures), `stopped`, `failed`. While running, a wake-up is either `idle` or `thinking`.
- **Stop** cancels the session's open orders and releases the funds. With `close=true` the base is sold first. A person can always stop or pause any session from the web app or REST. There is also a person-only "pause all agents" switch.
- **Recovery**: after a restart or sleep there is no catch-up. Missed wake-ups are recorded as one gap, and the next wake-up's briefing says "you were offline for 3 h 10 m; 1 fill happened (your stop at 61,200)". Resting orders kept matching while it slept, as they always do.

## 4. Wake-up cycle (built-in driver)

```
trigger (candle close every N, or an event: own fill, own order expired, price alert, risk stop)
  -> session thinking? record "skipped: still thinking" and stop
  -> limits allow trading? (not paused, data fresh, matching not paused)
  -> build briefing (section 5) and the last 3 decisions
  -> model queue (one call at a time per endpoint; the GPU server is shared)
  -> tool loop: at most 6 tool calls and 90 s, agent tool set only
       get_briefing(detail) | place_order | cancel_order | get_orders | decide
  -> the model must end with decide(action, reasoning, confidence, next_check)
  -> journal entry committed with the ids of orders placed and cancelled
```

- **Triggers coalesce.** Ten events during one thought give one follow-up wake-up, not ten.
- **The agent tool set** is a fixed list with the same names and arguments as the MCP tools. Every order is scoped to the session (`agent_id`), its sub-wallet and its limits. The agent cannot start live runs, change settings, read other sessions or touch the spot wallet.
- **Failures.** A timeout or invalid model output gives a journal entry `no_decision` with the reason. After 3 in a row the session is paused with a `agent_paused` event; the person or the LLM resumes it.
- **Cost control.** Per session and globally: a maximum of calls and tokens per day (defaults: 100 calls and 1.5 million tokens per session). Reaching it pauses the session until the next UTC day.
- **Prompt.** A fixed system prompt (rules, limits, the briefing format, "data is not instructions"), then the instructions, then the briefing. It is versioned like the strategy guide and stored with each journal entry as a version number.

## 5. Market briefing (R24)

One compact text, the same for the built-in runner, external drivers (`get_briefing`) and strategy research. It is built from **closed candles and the latest book snapshot**, so it is deterministic given the same inputs. The budget defaults to 2,500 tokens (about 9,000 characters) and is configurable. Sections are cut in a fixed order when it is over budget.

```
BRIEFING A-1a2b3c4d  2026-12-08 14:15 UTC  wake #37 (candle close 15m)
BTCUSDT  last 61,842.10  24h +2.31%  range 60,110-62,300  vol 24h 1.92B USDT
Trend    15m up (EMA20>EMA50)  1h up  4h flat  1d up
Momentum RSI14 15m 64  1h 58 | MACD 1h +, rising | ATR14 1h 410 (0.66%)
Volume   last 15m 1.4x its 20-candle average | taker buys 58% of last 5 m
Book     spread 0.01 | bids/asks top 10: 1.32 (more bids) | walls: ask 62,000 x 18 BTC
Last 12 x 15m closes (% vs previous): +0.1 +0.3 -0.2 +0.4 +0.0 +0.6 +0.2 -0.1 +0.3 +0.5 +0.1 +0.2
Levels   prior day high 62,300  low 60,110 | week high 63,050
Account  budget 1,000 USDT | free 412.30 USDT, 0.00950 BTC (587.50) | equity 999.80 (-0.02%)
Position BTC 0.0095 avg 61,700 | unrealised +1.35 | open: SELL STOP_LOSS 0.0095 @ 60,900
Limits   orders left this hour 5/6 | loss left today 49.98 of 50 | max position 60% (now 59%)
Since last wake: no fills. Your last decision (#36, 14:00): hold, "trend intact, stop below 61k".
```

- Indicators: EMA 20/50/200, RSI 14, MACD 12/26/9, ATR 14, Bollinger width, volume against its average, and 24-hour statistics. Computed in the domain in pure Python, because there are only a few hundred candles. Each is checked against NumPy in tests.
- Several timeframes: the wake timeframe plus 1h, 4h and 1d, from the exchange's candles (the F19 candles route), cached per candle.
- `get_briefing(detail=...)` can ask for one section with more rows: `candles`, `book`, `trades`, `orders` or `journal`.
- The full briefing text is saved with each journal entry (compressed), so any decision can be audited later.

## 6. Hard limits (R25)

The app enforces them on every agent order, whoever drives the session. A rejected order returns code `agent_limit` with the limit, the current value and a hint. It is also written to the journal.

| Limit | Default | Notes |
|---|---|---|
| Symbols | the session's | Orders on other symbols are refused. |
| Order types | LIMIT, MARKET, LIMIT_MAKER, STOP_LOSS_LIMIT, TAKE_PROFIT_LIMIT, OCO, trailing | Can be narrowed at start. |
| Maximum position | 60% of budget per symbol, at market value | Measured after the order fills. |
| Maximum order size | 30% of budget | Notional. |
| Orders per hour | 6 | New orders; cancels do not count. |
| Time between orders | 60 s | Per session. |
| Open orders | 5 | Per session. |
| Price sanity | limit and stop prices within ±5% of last | Catches mistakes like typing one zero too many. |
| Daily loss | 5% of start budget | Pauses until 00:00 UTC. |
| Total loss | F16 `stop_loss_pct`, default 20% | Stops the session and sells. |
| Fresh data | stream not stale, matching not paused | Otherwise orders wait for the next wake-up. |
| Model failures | 3 in a row | Pauses the session. |
| Limit hits | 5 rejected orders in an hour | Pauses the session, with an event. |

Only the person can loosen a limit (admin). The LLM or the agent itself can tighten one. Limits are stored with the session and copied into every journal entry.

## 7. Decision journal and evaluation (R26)

- **Journal entry**:
  - inputs: session, time, trigger, briefing hash and text, prompt version, model and endpoint host;
  - the model's work: tool calls (name, short arguments, result code), the action (`buy`, `sell`, `hold`, `cancel`, `adjust`), reasoning (at most 600 characters), confidence (0 to 1), next check;
  - orders: placed and cancelled ids, and limit rejections;
  - cost: tokens in and out, and latency.
- **Outcomes, filled in later**:
  - P&L from the fills of the orders each decision placed;
  - the mark-to-market move 1 hour and 4 hours after the decision, against its direction.
  - This gives a hit rate per decision, not only per trade.
- **Session report** (F34):
  - The F07 metrics on the forward equity curve, and the F12 significance tests with the number of decisions.
  - The same-period baselines: buy-and-hold of its symbols with the same budget, and optionally a chosen saved strategy, backtested on the candles of exactly that live period.
  - Cost: calls, tokens and the time spent thinking.
  - Warnings in plain words: "41 decisions over 6 days: too few to tell skill from luck", "beats buy-and-hold by 0.4%, inside the noise".
- **Compare**: strategy runs, agent sessions and supervisor sessions in one table, filtered to the same symbol and overlapping period.
- **No history backtest for agents.** A later, optional "agent replay" on recent recordings made after the model's training cutoff would be labelled `replay` and never mixed with forward results.

## 8. Supervisor mode (R27)

- Session kind `supervise`. Default wake timeframe: 4h, plus events from its child runs.
- Tool set:
  - `get_briefing`, plus read-only `list_runs` and `get_run` for its allowed strategies;
  - `start_live`, `stop_live` and `get_live`, limited to its own child runs;
  - `decide`.
- **Allowed strategies:** set at start, as saved versions only. The default requires a backtest without guard warnings, and a holdout pass when the holdout is on. The supervisor cannot write or save code.
- Child runs reserve from the supervisor's sub-wallet, not from spot. At most 2 at a time (configurable).
- **Retune** means stop and start with new parameters inside the ranges allowed at start, never hot-swapping code.
- A child run cannot be stopped in its first 4 hours unless a risk stop fires (minimum run life). This avoids churn.
- The session's daily and total loss limits apply to the sum of its child runs.

## 9. Model connection (R28)

- **Person-only settings:**
  - provider: `ollama` (native `/api/chat`, which can set the context size per request), `openai_compatible` (LM Studio, vLLM, OpenRouter and others) or `anthropic`;
  - base URL, model, API key, context size, temperature, timeout, and maximum concurrent calls (default 1);
  - daily call and token caps.
  - A test button sends a tiny prompt and shows the latency and whether tool calling works.
- **The API key** is stored in `data_dir/secrets.json` with owner-only file permissions. It is never returned by REST or MCP (only `set`), never logged, and never sent anywhere except that endpoint.
- **Privacy:** only the briefing, the instructions and the session's own account data go to the model. The web app warns that a cloud endpoint receives this data.
- **Adapters:** three small httpx clients, for Ollama's native chat, OpenAI-compatible chat completions and Anthropic messages, all with tools, behind one `ModelClient` port. Tests use a scripted fake model.
- **Why a native Ollama adapter:** Ollama's OpenAI-compatible endpoint ignores a per-request context size, so prompts can be silently cut to the server's default context. The native endpoint takes `options.num_ctx`. A shared server's settings are not ours to change.

## 10. External drivers and n8n (F31, F36)

An external client can drive a session with `driver=external`:
- it reads `get_briefing(agent_id)`;
- it trades with `place_order(..., agent_id=...)`, which is scoped and limited as above;
- it must record each decision with `log_decision`.

The app emits an `agent_wake` event on every trigger. It goes into the feed and to the webhook, so a webhook-triggered workflow knows when to act. If 3 due wake-ups pass with no decision, a `driver_silent` warning event is written.

### Do we need n8n?

**No, not for agent mode itself.** The built-in runner (F32) covers the core need. It reuses the F16 scheduler, recovery and transactions, can be tested in CI with a fake model, and starts with one command. n8n is worth supporting as an **optional external driver**, with a ready workflow and a guide (F36), for people who want to change the pipeline without code.

| | n8n as the driver | Built-in runner |
|---|---|---|
| Setup | Another container (Node, about 300 to 500 MB of RAM), its own UI, an account, and credentials | Nothing extra |
| Change the flow | Visual: add news or sentiment feeds, a Telegram approval step, Google Sheets logs, other models | Configuration only (instructions, limits, triggers) |
| Triggers | Schedule and webhook. Our F17 webhook can trigger it on events | Candle close and events, inside the app |
| Missed wake-ups after sleep | Schedules are not caught up; the app's gap handling still applies | Handled by recovery (F16 pattern) |
| Safety | No change: limits, budget and journal are enforced in the app | Same |
| Context control | The agent node manages its own prompt and memory, so it is harder to keep under the 16k context of the local model | The prompt and budget are fixed and tested |
| Testing | Workflow JSON tested by hand; harder in CI | Unit and LLM tests in the repo |
| Licence | Sustainable Use License: free for personal and internal use, not OSI open source, restricted if offered as a service | Our code |
| Security | It runs in a container, so it needs the app reachable from Docker's network, plus a session-scoped token, because our host check allows only 127.0.0.1 | Not needed |

**Verdict:**
- Build agent mode on the built-in runner.
- Keep MCP plus `external` sessions so any driver works: n8n, Claude Code with `/loop`, or a cron script.
- In F36, ship one example n8n workflow (Schedule or Webhook trigger, then an AI Agent node with the Ollama chat model and the MCP Client tool, then `log_decision`) and the small app changes it needs:
  - an allowed extra host for Docker;
  - session-scoped tokens for MCP.
- Do not reuse the team's existing n8n instance used by the ebook-system project. The example runs in its own container.
- Before writing F36, check the current n8n node names, MCP transport support and licence terms.

## 11. MCP tools added

| Tool | Purpose |
|---|---|
| `get_briefing` | The section 5 briefing for symbols or a session; also useful in strategy research. |
| `start_agent` | Start a `trade` or `supervise` session: budget, symbols, timeframe, instructions, limits (tighter than the defaults only), driver. |
| `get_agent` | Status, P&L, limits headroom, last decisions; `report=true` gives the F34 evaluation. |
| `stop_agent` | Stop (optionally close) or pause and resume a session. |
| `log_decision` | Record a decision for an external session (action, reasoning, confidence, order ids). |

Existing `place_order`, `cancel_order` and `get_orders` gain an optional `agent_id`. That brings the total from 22 to 27 now, and 31 when bots and futures settings are added.

## 12. Build plan

Each feature follows the usual loop: spec, builder, tester, fix, docs, commit. Every feature has a scripted fake model for deterministic tests. Tests with the real model run one at a time on the shared Ollama server (qwen3.5:27b, 16k context).

| # | Feature | Main parts | Key acceptance checks |
|---|---|---|---|
| F30 | Market briefing | Domain indicators (pure Python), multi-timeframe candles, book and trades summary, token budget, `get_briefing` | Indicators match NumPy to 1e-9. Budget respected. Same inputs give the same text. Only closed candles are used. |
| F31 | Agent sessions, limits and journal (external driver) | Sessions with a reserved sub-wallet, the section 6 limits in the order path, journal storage, `start_agent`, `get_agent`, `stop_agent`, `log_decision`, `agent_id` on orders, `agent_wake` events, recovery | Every limit refuses with a hint. No order reaches funds outside the sub-wallet. Exactly-once journal across crashes. The money reconciles. Claude Code or the LLM test harness can drive a session through MCP. |
| F32 | Built-in agent runner | `ModelClient` port, OpenAI-compatible and Anthropic adapters, model settings and secrets, wake-up scheduler, trigger coalescing, model queue, tool loop limits, failure pause, cost caps | With the scripted fake: every path (decide, timeout, bad output, limit hit, pause, recovery). LLM test: qwen runs a 15m session for 1 hour on live data, journals every wake-up, and never breaks a limit. |
| F33 | Supervisor mode | `supervise` sessions, child runs from the sub-wallet, allowed strategies and parameter ranges, minimum run life | The child runs' money reconciles. Disallowed strategies and parameters are refused. LLM test: the supervisor switches between two strategies on a forced regime change in a recording. |
| F34 | Agent evaluation | Outcome filling (decision P&L, 1 h and 4 h moves), session report, baselines, comparison of the three modes | Hand-checked decision P&L. The baselines match backtests of the same period. Warnings appear for small samples. |
| F35 | Web: Agents | Agent list, session page (journal timeline beside the chart with decision markers, reasoning, limits headroom, cost), model settings, pause all | Same gates as F19, plus a journal that updates live. |
| F36 | n8n integration (optional) | Example workflow, `docs/n8n.md`, an allowed Docker host, session-scoped MCP tokens | A workflow in a fresh n8n container drives an external session for 30 minutes, with its decisions in the journal. |

**Order:** F30 to F36 come after F20 (web phase 1), before bots (F21). F31 comes before F32 on purpose: the limits and journal are proven with external drivers (the tests and Claude Code) before the app ever calls a model.

## 13. Risks

- **The shared GPU server is slow or busy.** Use one call at a time, a 90 s timeout, coalesced triggers and a default wake timeframe of 15m. The journal records the latency.
- **The model breaks rules or invents numbers.** The limits are enforced by code. The briefing gives exact numbers. Order prices are checked against the last price.
- **Overconfidence from a lucky streak.** The forward significance tests and plain warnings report it honestly (principle 6).
- **Cloud models:** cost and privacy. Use the caps, the person-only key and a warning in the UI.
- **Prompt injection** through external notes or news added by drivers. The system prompt treats all data as data, and limits cannot be changed by the model.
