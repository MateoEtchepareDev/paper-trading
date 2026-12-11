# Feature status

Updated by the lead at the end of each loop (see [development.md](development.md)). Order follows the [build order](design.md#8-build-order). Agent mode (F30 to F36, [agent-mode.md](agent-mode.md)) was added on 2026-12-08 and comes after F20, so its numbers are out of sequence.

| # | Feature | Requirements | Status | Spec | Finished |
|---|---------|--------------|--------|------|----------|
| F01 | Project setup: uv backend, folders, pytest, Ruff, Pyright, Compose skeleton | R12 | **done** | [F01](specs/F01-project-setup.md) | 2026-12-07 |
| F02 | Sandbox socket and speed prototype | R10 | **done** | [F02](specs/F02-sandbox-socket.md) | 2026-12-07 |
| F03 | Domain models, typed errors, exchange rules and fees (spot) | R3, R4, R9, R17 | **done** | [F03](specs/F03-domain-models-rules.md) | 2026-12-07 |
| F04 | _Merged into F03_ | | — | | |
| F05 | Account: order lifecycle, wallets, reservations (spot) | R4, R17, R19 | **done** | [F05](specs/F05-account-wallet.md) | 2026-12-07 |
| F06 | Candle matcher and engine (backtest loop) | R3, R4 | **done** | [F06](specs/F06-candle-matcher-engine.md) | 2026-12-07 |
| F07 | Metrics | R5 | **done** | [F07](specs/F07-metrics.md) | 2026-12-07 |
| F08 | Market data: CCXT and Parquet store | R1, R17 | **done** | [F08](specs/F08-market-data.md) | 2026-12-07 |
| F09 | Strategy SDK, sandbox runner and strategy guide | R2, R9, R10 | **done** | [F09](specs/F09-strategy-sdk-runner.md) | 2026-12-07 |
| F10 | Backtest use case and MCP server, end to end | R5, R8, R9 | **done** | [F10](specs/F10-backtest-mcp-e2e.md) | 2026-12-07 |
| F11 | Run history, search and compare | R6 | **done** | [F11](specs/F11-run-history.md) | 2026-12-07 |
| F12 | Overfitting guard, holdout, significance | R11 | **done** | [F12](specs/F12-overfitting-guard.md) | 2026-12-07 |
| F13 | REST API and host/origin security | R7 | **done** | [F13](specs/F13-rest-api-security.md) | 2026-12-07 |
| F14 | Live order book stream and matcher | R20 | **done** | [F14](specs/F14-live-book-matcher.md) | 2026-12-07 |
| F15 | Paper orders and wallets through MCP and REST | R18, R19 | **done** | [F15](specs/F15-paper-orders-wallets.md) | 2026-12-08 |
| F16 | Live strategies, recovery and risk stops | R13 | **done** | [F16](specs/F16-live-strategies.md) | 2026-12-08 |
| F17 | Events and alerts | R16 | **done** | [F17](specs/F17-events-alerts.md) | 2026-12-08 |
| F18 | Web app setup: React, i18n, themes | R14 | **done** | [F18](specs/F18-web-setup.md) | 2026-12-08 |
| F19 | Web: Markets, Spot, Wallet, Orders, Alerts, Settings | R14, R17, R18 | **done** | [F19](specs/F19-web-trading-pages.md) | 2026-12-08 |
| F20 | Web: Strategies, Runs, Run detail, Compare, Live, Data | R14 | **done** | [F20](specs/F20-web-research-pages.md) | 2026-12-08 |
| F30 | Market briefing (`get_briefing`) | R24 | **done** | [F30](specs/F30-market-briefing.md) | 2026-12-08 |
| F31 | Agent sessions, hard limits and decision journal (external drivers) | R23, R25, R26 | **done** | [F31](specs/F31-agent-sessions.md) | 2026-12-08 |
| F32 | Built-in agent runner and model connection | R23, R28 | **done** | [F32](specs/F32-builtin-agent-runner.md) | 2026-12-08 |
| F33 | Supervisor mode | R27 | **done** | [F33](specs/F33-supervisor-mode.md) | 2026-12-08 |
| F34 | Agent evaluation and comparing the three modes | R26 | **done** | [F34](specs/F34-agent-evaluation.md) | 2026-12-08 |
| F35 | Web: Agents | R14, R23, R26 | **done** | [F35](specs/F35-web-agents.md) | 2026-12-08 |
| F36 | n8n integration (optional external driver) | R23 | **done** | [F36](specs/F36-n8n-driver.md) | 2026-12-10 |
| F21 | Bots: Spot Grid, DCA, Rebalancing | R22 | **done** | [F21](specs/F21-bots.md) | 2026-12-08 |
| F22 | Parameter sweeps | R15 | **done** | [F22](specs/F22-parameter-sweeps.md) | 2026-12-08 |
| F23 | Bar magnifier | R3 | **done** | [F23](specs/F23-bar-magnifier.md) | 2026-12-08 |
| F24 | Traditional markets (yfinance) | R1 | **done** | [F24](specs/F24-traditional-markets.md) | 2026-12-08 |
| F25 | USDⓈ-M futures | R21 | **done** | [F25](specs/F25-usdm-futures.md) | 2026-12-09 |
| F26 | OTO, OTOCO, take-profit orders, Futures Grid, TWAP, VP | R17, R22 | **done** | [F26](specs/F26-orders-and-bots-phase2.md) | 2026-12-10 |
| F27 | Bar replay | R14 | **done** | [F27](specs/F27-bar-replay.md) | 2026-12-10 |
| F28 | Margin and funding arbitrage | R17, R22 | **done** | [F28](specs/F28-margin-and-funding-arbitrage.md) | 2026-12-10 |
| F29 | Docker packaging, README and clean-install test | R12 | **done** | [F29](specs/F29-docker-packaging.md) | 2026-12-10 |

## Finished features

Each entry: date, how to test it, how it was tested, known limits.

- **F29 Docker packaging** (2026-12-10): `docker compose build pt-app` then `pt-app-sandbox`, `PT_FAKE_MARKET=1 docker compose up -d`, healthy; `/health`, `/`, one `get_wallet` MCP call; data survives a restart; cleaned up with only `pt-app*` objects. Gates green. Details and known limits (the `/mcp/` trailing slash) in the [spec](specs/F29-docker-packaging.md#result).
- **F27 Bar replay** (2026-12-10): `uv run pytest -q backend/tests/application/test_f27_replay.py` and `cd web; npx playwright test e2e/f27-replay.spec.ts`. A forward-only replay on stored candles with a virtual wallet, step, play and jump, orders that fill on the next bar, fills up to the cursor (REST, MCP and the page), stop saves a `replay` run; reload keeps the cursor. Full e2e in 4 batches: 125 passed. Known limits in the [spec](specs/F27-bar-replay.md#result).

- **F01 Project setup** (2026-12-07): `uv sync`, `uv run pytest`, `uv run python -m papertrading` then `/health`. Tested by 9 unit tests, all gates, probe files for the architecture rule, and `docker compose build`. Details in the [spec](specs/F01-project-setup.md#result).
- **F02 Sandbox socket** (2026-12-07): `uv run pytest -m docker` and the benchmark. 3,313 to 3,533 candles per second in Docker (target 2,000). 47 tests, plus manual protocol abuse and `docker inspect`. [Details](specs/F02-sandbox-socket.md#result).
- **F03 Domain models and rules** (2026-12-07): `uv run pytest backend/tests/domain`. 148 tests, plus manual probes of every filter, the rounding and the BNB fees. [Details](specs/F03-domain-models-rules.md#result).
- **F07 Metrics** (2026-12-07): `uv run pytest backend/tests/domain/metrics`. 75 tests, with NumPy cross-checks to 1e-9 on 1,000 realistic candles. Base-asset fee fix. [Details](specs/F07-metrics.md#result).
- **F05 Account and wallets** (2026-12-07): `uv run pytest backend/tests/domain/test_account.py backend/tests/domain/test_wallet.py backend/tests/domain/test_f05_tester.py`. 153 tests; the OCO full-fill bug and the quote-buy gap were fixed in round 1. [Details](specs/F05-account-wallet.md#result).
- **F08 Market data** (2026-12-07): `uv run pytest -m network` for real Binance downloads. 63 tests; 240/0/48 candle download checks against the live API. [Details](specs/F08-market-data.md#result).
- **F06 Candle matcher and engine** (2026-12-07): `uv run pytest backend/tests/domain/test_candle_matcher.py backend/tests/domain/test_engine.py backend/tests/domain/test_f06_tester.py`. 69 tests with hand-worked fills; stop-limit and OCO-intent fixes in round 1. [Details](specs/F06-candle-matcher-engine.md#result).
- **F09 Strategy SDK and runner** (2026-12-07): `uv run pytest sandbox/tests` and `uv run pytest -m docker`. Strategies written from the guide by the tester all ran; every error has a line and a hint; limits are proven in Docker; 1,562 candles per second. [Details](specs/F09-strategy-sdk-runner.md#result).
- **F10 Backtest use case and MCP server** (2026-12-07): `uv run pytest -m llm backend/tests/llm -s`. The success test passed on the first attempt with the local qwen3.5:27b: one sentence gave a validated backtest through MCP in 4 tool calls, and every number was reported correctly. [Details](specs/F10-backtest-mcp-e2e.md#result).
- **F11 Run history, search and compare** (2026-12-07): `uv run pytest backend/tests/adapters/test_f11_tester.py`. Runs and strategy versions are saved in SQLite, survive restarts, repeat exactly, and can be searched and compared; 9 MCP tools. [Details](specs/F11-run-history.md#result).
- **F12 Overfitting guard, holdout and significance** (2026-12-07): `uv run pytest backend/tests/adapters/test_f12_tester.py`. Attempts are counted, each result has a deflated Sharpe, t-statistic and bootstrap interval with plain warnings, and a frozen holdout hides the latest data until `validate_on_holdout`. [Details](specs/F12-overfitting-guard.md#result).
- **F13 REST API and host/origin security** (2026-12-07): `uv run pytest backend/tests/adapters/rest`. Everything MCP does is under `/api` (docs at `/api/docs`); foreign hosts and origins are refused; person-only settings need the admin token from the startup link. [Details](specs/F13-rest-api-security.md#result).
- **F14 Live order book stream and matcher** (2026-12-07): `uv run pytest backend/tests/domain/exchange/test_f14_tester.py` and `uv run pytest -m network backend/tests/network/test_live_stream.py`. Market orders walk the live 20-level Binance book with one fill per level; resting limits fill when trades print through; stops on the last trade; deterministic replay of recordings. [Details](specs/F14-live-book-matcher.md#result).
- **F15 Paper orders and wallets** (2026-12-08): `uv run pytest -m llm -s backend/tests/llm/test_trading_scenario.py`. The person (REST) and the LLM (MCP, 17 tools) trade one saved virtual spot account against the live Binance book; the ledger reconciles exactly; top-up and reset are person-only. [Details](specs/F15-paper-orders-wallets.md#result).
- **F16 Live strategies, recovery and risk stops** (2026-12-08): `uv run pytest backend/tests/application/test_f16_tester.py` and `uv run pytest -m llm -s backend/tests/llm/test_live_scenario.py`. Backtested strategies run on live Binance candles with reserved funds, fill on the live book, recover from restarts and sleep without inventing trades, and stop themselves at a loss, profit or price; stop and start are single transactions. 20 MCP tools. [Details](specs/F16-live-strategies.md#result).
- **F17 Events and alerts** (2026-12-08): `uv run pytest backend/tests/application/test_f17_tester.py`. One ordered event feed written in the same transaction as each change; Binance-style price alerts; an at-least-once, batched webhook set only by the person; SSE for the web app; `get_events` and `set_alerts` (22 MCP tools). [Details](specs/F17-events-alerts.md#result).
- **F18 Web app setup** (2026-12-08): `cd web && npm ci && npm run test && npm run build && npm run e2e`. React and TypeScript shell with navigation for every section, light and dark themes, English and Spanish, a typed API client, live events over SSE, the admin state, and the backend serving `web/dist`. [Details](specs/F18-web-setup.md#result).
- **F19 Web: Markets, Spot, Wallet, Orders, Alerts, Settings** (2026-12-08): `cd web && npm run build && npx playwright test`. Binance-style trading pages with the chart, book, trades, five order types, wallet with live sub-wallets, order history and CSV, alerts and settings. Money stays exact as decimal strings. A host sandbox and a fake market make e2e run offline. [Details](specs/F19-web-trading-pages.md#result).
- **F20 Web: Strategies, Runs, Run detail, Compare, Live, Data** (2026-12-08): `cd web && npm run build && npx playwright test`. The person sees and checks the LLM's work: versions and code, runs with the full F07 report (monthly, long/short, buy and hold), the guard panel, trades on the chart, comparisons, and live runs with their stops. Backtests, live runs and downloads can be started from the web under the same rules (attempts, holdout). [Details](specs/F20-web-research-pages.md#result).
- **F30 Market briefing** (2026-12-08): `uv run pytest -m llm -s backend/tests/llm/test_briefing_scenario.py`. `get_briefing` gives a compact, deterministic text within a token budget: trend on 4 timeframes, indicators checked against pandas on real candles, a book and trades summary, levels and the account. 23 MCP tools. [Details](specs/F30-market-briefing.md#result).
- **F31 Agent sessions, hard limits and decision journal** (2026-12-08): `uv run pytest -m llm -s backend/tests/llm/test_agent_external_scenario.py`. An LLM trades by itself through MCP in a session with its own reserved budget, app-enforced limits (only the person loosens), a journal linking reasoning to orders, wake-up events for external drivers, and recovery without catch-up. 27 MCP tools. [Details](specs/F31-agent-sessions.md#result).
- **F32 Built-in agent runner and model connection** (2026-12-08): `uv run pytest -m llm -s backend/tests/llm/test_agent_builtin_scenario.py`. The app drives an agent session by itself: the person sets the model (Ollama native, OpenAI-compatible or Anthropic; the key is stored locally and never shown), and each wake-up builds the briefing, runs a bounded tool loop scoped to the session and journals the decision. One model call at a time, failure pause, daily caps, crash recovery. [Details](specs/F32-builtin-agent-runner.md#result).
- **F33 Supervisor mode** (2026-12-08): `uv run pytest -m llm -s backend/tests/llm/test_supervisor_scenario.py`. An agent session that picks which qualified strategy version runs live (child runs funded from its sub-wallet), with parameter ranges, minimum run life, rolling start caps and loss limits on the sum of its children. The real model passed 2 of 3 on an uptrend-then-downtrend scenario. [Details](specs/F33-supervisor-mode.md#result).
- **F34 Agent evaluation** (2026-12-08): `uv run pytest backend/tests/application/test_f34_report.py`. Each decision gets its outcome (P&L of its orders or children, 1 h and 4 h moves, hit), and each session a report with F07 metrics, hit rates, calibration, buy-and-hold and strategy baselines on the same period, significance, cost and plain-word warnings. One table compares live runs, trade sessions and supervisors. [Details](specs/F34-agent-evaluation.md#result).
- **F35 Web: Agents** (2026-12-08): `cd web; npx playwright test e2e/f35-agents.spec.ts`. Agents list with start form (qualification from the backend) and pause-all; session page with decision markers beside the chart, a live journal timeline, limits headroom, cost, report and children; compare modes; model settings with a test button and a write-only key. [Details](specs/F35-web-agents.md#result).
- **F21 Bots** (2026-12-08): `uv run pytest -q backend/tests -k f21`; the web page is at `/bots`. Spot Grid, Spot DCA and Rebalancing, with Binance's settings: preview, backtest (counted as attempts), live with reserved funds, restart recovery and bot numbers; MCP and REST. Rebalancing runs as an agent session with a deterministic driver. [Details](specs/F21-bots.md#result).
- **F22 Parameter sweeps** (2026-12-08): `uv run pytest -q backend/tests -k f22`. Sweep a strategy over up to 200 combinations, each counted as an attempt first, with a ranked table, a heatmap and an isolated-peak warning; MCP, REST and the web Sweep page. [Details](specs/F22-parameter-sweeps.md#result).
- **F23 Bar magnifier** (2026-12-08): `uv run pytest -q backend/tests -k f23`. An optional backtest setting that resolves candles where both OCO exits trigger from smaller candles (fetched only for those), with counts on the run. [Details](specs/F23-bar-magnifier.md#result).
- **F24 Traditional markets** (2026-12-08): `uv run pytest -q backend/tests -k f24`. Stocks, ETFs and indexes from Yahoo (yfinance), stored, charted and backtested with sessions, half days, 252-day annualisation and stock rules. Backtest only: live trading is refused. [Details](specs/F24-traditional-markets.md#result).
- **F36 n8n integration** (2026-12-10): `uv run pytest -m n8n -q -s backend/tests/n8n`. An n8n workflow (pinned `n8nio/n8n:3.5.4`) drives an agent session through MCP with webhook wake-ups. AC4 real-model run on qwen3.5:27b (team Ollama): 34 decisions, 29 `agent_wake` events, 35 successful n8n executions, 0 "Session not found"; container and volume removed. Details in the [spec](specs/F36-n8n-driver.md#result).
- **F26 OTO, OTOCO, TP orders, Futures Grid, TWAP, VP** (2026-12-10): `cd web; npm run build; npx playwright test e2e/f26-orders.spec.ts` and `uv run pytest -q backend/tests`. Spot OTO and OTOCO, futures take-profit, attached TP/SL, GTD, TWAP and VP algo orders, and `bot.futures_grid`, with web forms in en and es. Tested by 39 tester tests, 6 e2e tests and the full e2e (4 batches). Known limits in the [spec](specs/F26-orders-and-bots-phase2.md#result).

## Final whole-project test, 2026-12-10

- Ruff clean. Backend: domain 929 passed; application 1,072 passed (86 files in 6 groups); adapters 527 passed, 2 skipped; the rest of `backend/tests` 14 passed (network, llm, docker and n8n markers deselected). Pyright 0 errors.
- Web: lint and typecheck clean; `npm test` 432 passed (31 files); `npm run build` ok.
- E2E: 18 spec files in 4 batches: 30, 35, 24 and 44 passed (133 in all). One flake: `trading.spec.ts` "a market buy fills" failed once in batch 4 and passed on a single rerun (790 ms). Cause not captured.
- Fixed in this run: sweep REST and MCP now have tests that refuse NaN and Infinity in `initial_quote` with `invalid_request` (the code already refused them through `finite_decimal`).

## Resume here

- **Now:** Phase 2, strategy research, started 2026-12-11 (user's go). Plan, protocol and journal: [research.md](research.md). Next steps are at the end of its journal.
- **GitHub:** private repo github.com/MateoEtchepareDev/paper-trading (`origin`). The user asked Claude to run all GitHub commands; push `main` after each feature commit. `gh` is logged in as MateoEtchepareDev (the active account).
- Test policy: builders run only their feature's e2e; the lead runs the full e2e once at feature close, alone (memory).
