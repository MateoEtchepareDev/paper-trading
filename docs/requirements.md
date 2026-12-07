# AI-First Paper Trading Platform: Base Requirements

Status: draft. Each requirement will be detailed later.

## Idea

Ask an LLM for a trading strategy; it writes it, backtests it on this platform, reads the results and improves it. Then it runs on live prices with virtual money.

The LLM can also **trade by itself** (agent mode): it wakes up on live data, reads a compact market briefing, reasons and places orders within hard limits, and every decision goes into a journal. Or it can **supervise** tested strategies, choosing which ones run as the market changes. The app compares the three modes (strategy, agent, supervisor) on the same live market. Design: [agent-mode.md](agent-mode.md).

It is also a practice exchange: the sections, order types and rules match Binance, so a trader who practises here, alone or with their LLM, finds no big difference when moving to Binance. See [exchange-parity.md](exchange-parity.md).

A personal tool: it runs on each trader's own computer, for their own AI.

- **Backtesting:** crypto and traditional markets
- **Real-time paper trading:** crypto only
- **Where it runs:** entirely on the user's computer, with no servers of ours
- **Interface:** web app served locally and opened in the browser. Windows first
- **Packaging:** Docker

```
"Create a momentum strategy for BTC"
        |
   LLM (Claude, etc.) --> MCP --> REST API --> Backtest engine --> Market data
        ^                                            |
        +------------- results and metrics ----------+

Agent mode:
   live candles / events --> wake-up --> briefing --> LLM --> orders (within hard limits)
                                                       |
                                               decision journal --> forward evaluation
```

## AI-first principles

The LLM is the main user and can start and stop live paper trading on its own. In the web app a person watches, stops runs and can also trade by hand, with the same orders and wallets as the LLM.

1. **Everything through MCP:** no manual step. Task-level tools grouped by app section, listed by `get_guide` (see [design.md](design.md#10-mcp-tools)).
2. **Self-describing:** the platform tells the LLM the strategy format, available data and examples. Works with any LLM.
3. **Fixable errors:** what failed, where and how to fix it.
4. **Summary first:** short results, details on request.
5. **Fast checks:** validate and dry-run a strategy in seconds.
6. **Honest reporting:** every attempt is counted and weak results get warnings. Hiding data for validation is the user's choice.
7. **Memory:** the LLM can read past experiments and what already failed.
8. **No model bundled:** users bring their own. Strategy mode needs no model connection. Agent mode calls the model endpoint the person configures (local such as Ollama, or a cloud API), or is driven from outside through MCP.

**Success test:** from a clean install, one sentence to the LLM produces a validated backtest without touching code or the web app.

**Agent success test:** one sentence starts an agent session with a budget and limits. For one hour it makes and journals a decision on every wake-up from live data, never breaks a limit, and its report states honestly whether the result means anything.

## Requirements

| #   | Requirement           | Description |
|-----|-----------------------|-------------|
| R1  | Market data           | Download and store historical price data (OHLCV) locally, for crypto and traditional markets. |
| R2  | Strategy format       | One simple, documented way to write a strategy, with parameters the platform can change. Ships with example strategies, including the common bot types: grid, DCA and rebalancing. |
| R3  | Backtest engine       | Run a strategy over historical data, with no access to future data. Optional **bar magnifier**: when a stop and a target both fall inside one candle, use smaller candles to find which was hit first. |
| R4  | Simulated broker      | Virtual cash, orders, positions, fees and slippage. Order size as a fixed amount, a quantity or a % of equity. Pyramiding limit (how many entries in the same direction). Strict limit fills: a limit order fills only if the price trades through it. Margin and leverage later. |
| R5  | Results and metrics   | Equity curve, trade list and the full metric set in [design.md](design.md#9-metrics): returns, risk, trade statistics, concentration and significance, for all trades and split into longs and shorts. Monthly and yearly returns table. Buy-and-hold benchmark. |
| R6  | Run history           | Save every run (code, parameters, data, results) so it can be repeated and compared. |
| R7  | REST API              | Everything the platform does is available through the API. |
| R8  | MCP server            | The main interface: a few task-level tools an LLM can call, backed by the API. |
| R9  | AI-friendly feedback  | Compact results and clear errors, so the LLM can fix and iterate on its own. |
| R10 | Safe execution        | Strategy code runs in an isolated Docker container, with no network and with time and resource limits. |
| R11 | Overfitting guard     | Count every attempt and warn about weak results. The user can also hide part of the data for validation (configurable, default 0%). Report a **deflated Sharpe** (adjusted for the number of attempts) and the statistical significance of each result. Warn when a few trades make most of the profit. |
| R12 | Easy setup            | With Docker installed, the platform starts on the end user's computer with a single command. No servers of ours. |
| R13 | Real-time paper trading | Run a strategy on live crypto prices with virtual money, using the same strategy code as the backtest. The LLM can start and stop runs. Recovers after the computer sleeps, restarts or loses connection. Each run has **automatic risk stops** (stop at a loss %, a profit target or a price) and shows realised and unrealised P&L, APR and runtime. |
| R14 | Web interface           | See strategies, backtest results, charts and live runs in the browser, through the REST API. Trades drawn on the price chart. Compare page sortable by any metric, with attempt counts shown. **Bar replay** to step through a backtest candle by candle (later). Light or dark theme and a language selector for the UI only (English by default, Spanish as the only other language). Data-dense, with red and green candles. |
| R15 | Parameter sweeps        | Run one strategy over a grid of parameter values and show the results as a table and a heatmap. Every combination counts as an attempt (R11). |
| R16 | Alerts                  | Notify on live-run events: fills, risk stops, gaps and failures. In the web app (browser notifications) and, if the user sets one, a webhook URL. The LLM reads the same events through MCP. |
| R17 | Binance parity          | Same main sections as Binance (Markets, Spot, Futures, Bots, Wallet, Orders, Alerts, Settings), same order types and the same symbol, fee, margin and funding rules. Details in [exchange-parity.md](exchange-parity.md). |
| R18 | Manual trading          | A person can place, change and cancel paper orders in the web app. The LLM uses the same orders through MCP. Each order records its source. |
| R19 | Virtual wallets         | Spot and futures wallets (margin later) with free and locked balances, transfers, virtual top-up and reset. Bots and live strategies reserve funds from them. |
| R20 | Live order book fills   | Live paper orders fill against the live public order book and trades, not only against closed candles. |
| R21 | Futures                 | USDⓈ-M perpetuals: leverage, cross or isolated margin, one-way or hedge mode, TP/SL, reduce-only, mark price, funding and liquidation, in backtests and live. |
| R22 | Preset bots             | Spot Grid, Spot DCA, Rebalancing, then Futures Grid, TWAP and VP, with Binance's settings. Each can be backtested before it starts. |
| R23 | Agent trading           | The LLM trades by itself on live data in an **agent session**: its own reserved budget, 1 to 3 symbols, a wake timeframe, instructions, and wake-ups on candle closes and on its own events. It uses the same orders, matcher and risk stops as everything else. Driven by the app (built-in runner) or from outside through MCP. Recovers after sleep or restart without catching up missed wake-ups. |
| R24 | Market briefing         | One compact, deterministic text for the model: price and 24h statistics, trend on several timeframes, common indicators, volume, order book and trades summary, account, position, limits headroom and recent decisions. Within a token budget (default 2,500). Available to every mode through MCP. |
| R25 | Agent hard limits       | Enforced by the app on every agent order, whatever the model says: symbols, order types, maximum position and order size, orders per hour, time between orders, open orders, price sanity, daily and total loss, fresh data. Repeated failures or limit hits pause the session. Only the person can loosen a limit; a person can always pause or stop any session. |
| R26 | Decision journal and evaluation | Every wake-up is recorded: what the model saw, its reasoning, actions, orders, tokens and time. Outcomes per decision are filled in later. Sessions are evaluated forward only, with the R5 metrics, R11 significance, buy-and-hold and strategy baselines on the same period, and plain warnings for small samples. Strategy runs, agent and supervisor sessions can be compared together. |
| R27 | Supervisor mode         | The LLM starts, stops and retunes live strategy runs (R13) from an allowed list of tested strategy versions and parameter ranges, inside its own budget and limits. It never writes or swaps code. |
| R28 | Model connection        | The person sets the model endpoint: OpenAI-compatible (Ollama, LM Studio, vLLM, OpenRouter and others) or Anthropic, with model, key, timeouts, concurrency and daily call and token caps. The key stays on the computer and is never shown again. External drivers (n8n, Claude Code, scripts) work through MCP without it. |

## Decisions

1. **Hidden validation data is the user's choice.** Testing many versions on the same history can make one look great by luck. How to deal with that depends on the user. The hidden share is configurable and **defaults to 0%** (off). When it is on, the platform keeps that data hidden from the LLM. The guide must explain this.
2. **Backtests run until they finish.** The call waits for the result for up to 10 minutes (configurable), then returns the run id while the backtest keeps running.
3. **Live runs at once:** configurable, depending on the user's hardware.
4. **Agents are evaluated forward only.** A model may have seen past prices in training, so backtesting an agent on history would leak the future. Agent results come from live paper trading after the session starts (R26).
5. **The built-in runner is the default agent driver; n8n is optional.** The app enforces limits, budget and journal for every driver. n8n is supported as an external driver with an example workflow, because it makes the pipeline easy to change (news, approvals, notifications), but it is not needed. Reasons in [agent-mode.md](agent-mode.md#do-we-need-n8n).

## Not in scope for now

- Real-money trading, deposits and withdrawals
- Earn, Launchpool, airdrops, copy trading, P2P, Pay, NFT and Convert
- COIN-M futures and options
- User accounts and multi-user support
- High-frequency or tick-level data
- Agents trading faster than 1-minute wake-ups, or backtesting agents on history (see decision 4)

## Open questions

1. **Traditional markets:** which ones first (stocks, ETFs, forex)?
2. **Architecture and tech stack:** proposed in [architecture.md](architecture.md), pending approval.

## Compared with TradingView and Binance

Reviewed in December 2026, to see what is worth adding.

- **From TradingView's Strategy Report:** gross profit and loss, max run-up, the long/short split, largest trade as % of gross, outliers, average bars in trade, max position held, the monthly returns table, bar magnifier, strict limit fills, pyramiding and order-size modes, trades on the chart, and bar replay.
- **From Binance trading bots:** grid, DCA and rebalancing as ready-made strategies, realised and unrealised P&L, APR and runtime for live runs, automatic stop rules for bots, and alerts.
- **Our advantages over both:** an attempt counter, a deflated Sharpe and significance tests, drawdown duration, Calmar, worst losing streak, an isolated sandbox and an LLM-first interface. TradingView only gets advanced statistics from community scripts, and Binance has no general strategy tester.

## Similar projects

| Project | What to learn from it |
|---------|-----------------------|
| [QuantConnect MCP](https://github.com/QuantConnect/mcp-server) | LLM to strategy to backtest flow, on their cloud platform. |
| [Alpaca MCP](https://github.com/alpacahq/alpaca-mcp-server) | Paper trading tools for an LLM, through a broker API. |
| [Freqtrade Dev MCP](https://github.com/dasein108/freqtrade_dev_mcp) | MCP over an existing crypto engine, with strategy optimization. |
| [Backtrader MCP](https://github.com/cloudQuant/backtrader-mcp) | Local-first, reproducible datasets, bounded backtest processes. |
| [AI-Trader](https://github.com/whchien/ai-trader) | Backtrader framework with a built-in MCP server. |
| [Jesse MCP](https://github.com/bkuri/jesse-mcp) | MCP tools for managing strategies. |

Candidate engines if we do not build our own: [backtesting.py](https://github.com/kernc/backtesting.py) (simplest), [vectorbt](https://github.com/polakowo/vectorbt) (fastest), [nautilus_trader](https://github.com/nautechsystems/nautilus_trader) and [LEAN](https://github.com/QuantConnect/Lean) (more complete, more complex). Check licenses before choosing.
