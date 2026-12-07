# Use cases, data flows and files

Status: draft. Follows the light hexagonal architecture in [architecture.md](architecture.md).

## 1. Use cases

| #    | Use case | MCP tool | REST | Requirements |
|------|----------|----------|------|--------------|
| U1   | Learn the platform: strategy format, rules, examples | `get_guide` | GET `/guide` | R2, R9 |
| U2   | List and download market data | `list_data`, `download_data` | `/data` | R1 |
| U3   | Check a strategy with a quick dry run | `validate_strategy` | POST `/strategies/validate` | R2, R9 |
| U4   | Save a strategy version | `save_strategy` | `/strategies` | R6 |
| U5   | Run a backtest | `run_backtest` | POST `/runs` | R3, R4, R5 |
| U6   | Get a run's summary or details | `get_run` | GET `/runs/{id}` | R5, R9 |
| U7   | Search past experiments | `list_runs` | GET `/runs` | R6 |
| U8   | Compare runs | `compare_runs` | GET `/runs/compare` | R6 |
| U9   | Validate on hidden data | `validate_on_holdout` | POST `/runs/{id}/holdout` | R11 |
| U10  | Start live paper trading | `start_live` | POST `/live` | R13 |
| U11  | Check live runs | `get_live` | GET `/live` | R13, R14 |
| U12  | Stop a live run | `stop_live` | POST `/live/{id}/stop` | R13 |
| U13  | Resume live runs after sleep or restart | automatic | none | R13 |
| U14  | Run a parameter sweep | `run_sweep` | POST `/sweeps` | R11, R15 |
| U15  | Read live-run events and set alerts | `get_events`, `set_alerts` | `/events`, `/alerts` | R16 |
| U16  | See markets, prices and the order book | `get_market` | `/markets` | R17 |
| U17  | Place, change and cancel paper orders | `place_order`, `cancel_order` | `/orders` | R17, R18 |
| U18  | See open orders, history and positions | `get_orders`, `get_positions` | `/orders`, `/positions` | R17, R18 |
| U19  | See and manage wallets | `get_wallet`, `transfer` | `/wallet` | R19 |
| U20  | Start and stop a preset bot | `start_bot`, `stop_bot` (backtest it with `run_backtest`) | `/bots` | R22 |
| U21  | Change futures settings: leverage, margin mode, position mode | `set_futures_settings` | `/futures/settings` | R21 |
| U22  | Read a market briefing | `get_briefing` | GET `/briefing` | R24 |
| U23  | Start an agent or supervisor session | `start_agent` | POST `/agents` | R23, R25, R27 |
| U24  | Check a session, its journal and its report | `get_agent` | GET `/agents/{id}`, `/agents/{id}/journal`, `/agents/{id}/report` | R23, R26 |
| U25  | Pause, resume or stop a session | `stop_agent` | POST `/agents/{id}/stop`, `/pause`, `/resume` | R23, R25 |
| U26  | Record a decision (external driver) | `log_decision` | POST `/agents/{id}/decisions` | R23, R26 |
| U27  | Set the model connection and loosen limits (person only) | none | PUT `/settings/model`, `/agents/{id}/limits` | R25, R28 |

The web app uses the REST column (R14).

## 2. Request lifecycle

```
MCP tool or REST route
  -> input schema validation
  -> use case (application)
       -> domain (rules)
       -> ports -> outbound adapters (data, storage, sandbox)
  -> result or typed error
  -> formatter (short summary for MCP, JSON for REST)
```

Errors are defined once, each with a code, an English message, a location and a hint. MCP and REST only format them. The web app uses the code to show its own translated text.

## 3. Data flows

### Backtest (U5)

1. Validate the request: strategy version, symbol, timeframe, dates, parameters.
2. Load candles, downloading them if missing.
3. The guard removes the holdout period, if the user set one, and records the attempt.
4. Create the run as `queued` and start it as a background job.
5. Open a sandbox session and load the strategy.
6. For each candle: fill pending orders, update the portfolio, send the candle and portfolio to the sandbox, receive new orders.
7. Calculate metrics and warnings.
8. Save the run: code, parameters, data fingerprint, trades, equity, metrics.
9. Return the summary. The call waits for the result and sends progress updates. If the maximum wait (default 10 minutes) passes, it returns the run id. If that happens, or the client disconnects, the run continues and is found later with `get_run` or `list_runs`.

Orders created on one candle fill at the next candle's open.

Fill rules in step 6:

- **Strict limit fills:** a limit order fills only if the candle trades through its price, not just touches it.
- **Bar magnifier** (optional, per run): when a stop and a target both fall inside one candle, the broker reads the smaller candles for that period (for example 1-minute candles inside a 1-hour candle) to find which was hit first. It downloads the smaller candles in step 2. Without them, the worse outcome is assumed and the run carries a note.
- **Pyramiding:** an entry beyond the limit is rejected with a clear error code.

### Parameter sweep (U14)

1. Validate the parameter grid against the strategy's declared parameters and the combination limit.
2. Record every combination as an attempt (R11) before running anything.
3. Run the combinations as backtest jobs, in parallel up to the worker limit.
4. Return a ranked table, a heatmap for two chosen parameters, and a warning when the best result is an isolated peak instead of a stable area.

### Holdout validation (U9)

Only available when the user sets a holdout above 0% (the default). With 0%, results carry a note that they were not validated on unseen data.

1. Take an existing run's exact code and parameters.
2. Run it on the hidden period.
3. Record the use. Each further look at the same data makes the result less trustworthy, so warn.

Attempts are counted per symbol and period as well as per strategy, so renaming a strategy does not reset the count.

### Live paper trading (U10, U12)

1. Check the active run limit (person-only setting, default 3).
2. Write the run as `starting`; in the same transaction, reserve its funds from the spot wallet into its own sub-wallet and mark it `running`.
3. Load warm-up candles and open a sandbox session.
4. The poller fetches each closed candle 2 s after the candle boundary. The strategy's `on_candle` runs with the same context as in backtests.
5. The strategy's orders go to the live order book matcher (as the person's and the LLM's orders do), under source `strategy` with the run id.
6. Save candle time, orders, fills, the equity point and events in one transaction, so no candle is processed twice.
7. Check the run's risk stops after every candle and on trade prices (loss %, profit target, price levels). If one hits, cancel the run's orders, market-sell its base, and release its funds. All of this is one transaction with the run's final state.
8. Write events (fill, risk stop, gap, failure) and send the alerts the user set up (U15).
9. Stop releases what is left to the spot wallet (with `close=true`, the base is sold first).

Live fills come from the live book, so live results differ from the backtest by spread, slippage and timing (see exchange-parity.md).

### Paper order (U17)

1. Check the symbol filters (tick size, step size, minimum value) and the free balance. Reject with Binance's reason if they fail.
2. Lock the funds and save the order with its source (`manual`, `llm`, or a bot or strategy id).
3. The live matcher checks it on each order book and trade update: market orders fill against the book levels, limit orders when the price trades through them, stops on last or mark price.
4. On a fill: charge the fee in Binance's commission asset, update balances and positions, record the trade, send events.
5. Futures: every funding time, charge or pay funding. On each mark price update, check the liquidation price.

### Recovery (U13)

1. On start, or when a time jump is detected, find runs marked as running.
2. Fetch the missed candles.
3. Rebuild the strategy by replaying history and ignoring the orders it returns. Settle runs left `starting`, and any run whose status and reservation disagree.
4. Update the portfolio value, record the gap and resume. No trades are invented for the gap.
5. Orders left pending from before the gap are cancelled.

Strategies that keep their own memory may behave differently after a rebuild. R2 must address this.

### Strategy failure

Crash, timeout or memory limit in the sandbox -> the run is marked `failed` -> the error returns the line and a hint. The app keeps running.

## 4. Files

```
backend/
  pyproject.toml
  Dockerfile
  src/papertrading/
    main.py                  # wires adapters to use cases, starts the app
    config.py                # settings and limits

    domain/
      models.py              # Candle, Order, Trade, Position, Run, LiveRun, Strategy
      errors.py              # typed errors with hints
      engine/step.py         # one candle, used by backtest and live
      engine/backtest.py     # loop over history
      broker/broker.py       # fills, cash, positions
      broker/costs.py        # fees and slippage
      broker/fills.py        # strict limit fills, bar magnifier
      broker/sizing.py       # order size modes, pyramiding
      metrics/returns.py     # returns, volatility, run-up, monthly table, buy and hold
      metrics/risk.py        # drawdown, Sharpe, Sortino, Calmar
      metrics/trades.py      # trade statistics, long/short split, concentration
      metrics/significance.py  # deflated Sharpe, t-stat, bootstrap interval
      metrics/live.py        # realised and unrealised P&L, APR, runtime
      guard/holdout.py       # data split
      guard/warnings.py      # attempt-based and weak-result warnings
      live/state.py          # state machine and gap rules
      live/risk_stops.py     # automatic stop rules
      live/events.py         # event types for alerts
      exchange/rules.py      # symbol filters, fee tiers, commission asset
      exchange/orders.py     # order types, time in force, OCO, OTO, trailing
      exchange/matcher.py    # matcher port: candle matcher and order book matcher
      exchange/wallet.py     # free and locked balances, transfers, reservations
      exchange/futures.py    # leverage, margin, mark price, funding, liquidation
      bots/grid.py, bots/dca.py, bots/rebalance.py, bots/twap.py

    application/
      ports.py               # market data, repositories, sandbox, clock
      get_guide.py           # U1
      market_data.py         # U2
      strategies.py          # U3, U4
      run_backtest.py        # U5
      runs.py                # U6, U7, U8
      validate_holdout.py    # U9
      live_control.py        # U10, U11, U12
      live_runner.py         # candle processing for live runs
      recovery.py            # U13
      sweeps.py              # U14
      alerts.py              # U15
      markets.py             # U16
      trading.py             # U17, U18, U21
      wallets.py             # U19
      bots.py                # U20
      live_matching.py       # feeds order book updates to the matcher
      jobs.py                # background jobs

    adapters/
      inbound/mcp/server.py
      inbound/mcp/tools.py
      inbound/mcp/formatters.py    # short summaries
      inbound/rest/app.py          # also serves the web build
      inbound/rest/routes/         # guide, data, strategies, runs, live
      inbound/rest/schemas.py
      inbound/rest/security.py     # host and origin checks
      outbound/market_data/ccxt_source.py
      outbound/market_data/yfinance_source.py
      outbound/storage/database.py     # SQLite connection, schema, migrations
      outbound/storage/repositories.py
      outbound/storage/candle_store.py # Parquet
      outbound/sandbox/client.py
      outbound/clock.py
      outbound/notify/webhook.py       # alert webhooks
      outbound/market_data/ccxt_stream.py  # live order book, trades, mark price

    guide/strategy_guide.md  # what the LLM reads

  tests/
    domain/                  # engine, broker, metrics, guard
    application/             # use cases with fake adapters
    adapters/
    e2e/                     # one sentence flow through MCP tools

protocol/messages.py         # shared by app and sandbox: load, candle, orders, error, close

sandbox/
  Dockerfile
  runner/server.py           # listens on the local socket
  runner/session.py          # one process per strategy, with limits
  runner/sdk.py              # what a strategy can import
  tests/

web/
  src/api/                   # REST client
  src/i18n/en.json           # UI texts, default language
  src/i18n/es.json           # Spanish
  src/theme/tokens.css       # light and dark colors
  src/pages/                 # Markets, Spot, Futures, Bots, Wallet, Orders, Alerts, Settings,
                             # Strategies, Runs, RunDetail, Compare, Sweep, Live, Data
  src/components/            # CandleChart (with trades), EquityChart, MetricsTable, MonthlyReturns,
                             # TradesTable, SweepHeatmap, Replay, RunStatus, Alerts,
                             # OrderBook, RecentTrades, OrderForm, OrdersTabs, PositionsTable
  src/App.tsx

examples/                    # momentum, mean reversion, grid, DCA, rebalancing
docker-compose.yml
.gitignore
.dockerignore
README.md                    # install and connect your LLM
```

Python packages also need `__init__.py` files. Web build configuration files come from the Vite template.

## 5. Coverage check

| Requirement | Where |
|-------------|-------|
| R1 Market data | `market_data.py`, market data adapters, `candle_store.py` |
| R2 Strategy format | `sdk.py`, `strategy_guide.md`, `examples/` |
| R3 Engine | `domain/engine/`, `broker/fills.py` (bar magnifier) |
| R4 Broker | `domain/broker/` |
| R5 Metrics | `domain/metrics/`, `MetricsTable`, `MonthlyReturns` |
| R6 History | `runs.py`, `repositories.py` |
| R7 REST | `inbound/rest/` |
| R8 MCP | `inbound/mcp/` |
| R9 Feedback | `errors.py`, `formatters.py` |
| R10 Safety | `sandbox/`, `docker-compose.yml` |
| R11 Overfitting | `domain/guard/`, `validate_holdout.py`, `metrics/significance.py` |
| R12 Setup | `docker-compose.yml`, `README.md` |
| R13 Live | `live_runner.py`, `live_control.py`, `recovery.py`, `domain/live/`, `metrics/live.py` |
| R14 Web | `web/` |
| R15 Sweeps | `sweeps.py`, `SweepHeatmap` |
| R16 Alerts | `alerts.py`, `live/events.py`, `notify/webhook.py`, `Alerts` |
| R17 Parity | `domain/exchange/`, the web pages in [exchange-parity.md](exchange-parity.md) |
| R18 Manual trading | `trading.py`, `OrderForm`, `OrdersTabs` |
| R19 Wallets | `exchange/wallet.py`, `wallets.py`, `Wallet` page |
| R20 Live fills | `exchange/matcher.py`, `live_matching.py`, `ccxt_stream.py` |
| R21 Futures | `exchange/futures.py`, `Futures` page |
| R22 Bots | `domain/bots/`, `bots.py`, `Bots` page |
| R23 to R28 Agent mode | `domain/agent/` (indicators, briefing, limits), `application/{agents,agent_runner,briefing,journal}.py`, `outbound/model/{openai_compat,anthropic}.py`, `Agents` page. Details in [agent-mode.md](agent-mode.md). |

## 6. Found while tracing the flows

- **Long backtests** run as background jobs, so a client that stops waiting does not stop the run.
- **Ports:** inside Docker the app listens on all container interfaces, and Compose publishes it only on `127.0.0.1`.
- **Sandbox socket:** a shared-volume socket with networking disabled must be proven with a small prototype first.
- **LLM clients:** the plan is MCP over HTTP. A client that only supports stdio would need a small bridge.

## 7. Decisions

| Setting | Default | Notes |
|---------|---------|-------|
| Holdout share | 0% (off) | The user's choice. Uses the most recent data. |
| Maximum wait for `run_backtest` | 10 minutes | Then returns the run id. The run keeps going. |
| Live runs at once | to be set | Depends on the user's hardware. |
| Bar magnifier | off | Needs smaller candles to be downloaded. When off, the worse outcome is assumed for ambiguous candles. |
| Strict limit fills | on | Touching the price is not enough. |
| Pyramiding | 1 entry | Per direction. |
| Sweep size | 200 combinations | Each one counts as an attempt. |
| Annualisation | 365 days for crypto, 252 for stocks and ETFs | Taken from the market, not set by the user. |
| Outlier trade | P&L more than 3 standard deviations from the mean | Used in the concentration warnings. |
| Alert webhook | none | Only sent if the user sets a URL. |

`guide/strategy_guide.md` must explain that testing many versions on the same history can make one look great by luck, and that using a holdout is the user's decision.

## 8. Build order

1. Sandbox socket and speed prototype.
2. **Exchange model** in the domain: order types, symbol rules, fees and wallet. Designed with futures in mind, built for spot first.
3. Engine with the candle matcher, and metrics.
4. One backtest end to end through MCP, with crypto data (the success test).
5. History, guard, REST.
6. Live: order book matcher, paper orders from the person and the LLM, wallets, live strategies, recovery, risk stops, events and alerts.
7. Web app, parity phase 1: Markets, Spot, Wallet, Orders, Alerts, Settings, plus Strategies, Runs, Compare, Live and Data.
7b. **Agent mode** ([agent-mode.md](agent-mode.md#12-build-plan)): market briefing, then agent sessions with limits and journal (external drivers first), the built-in runner, supervisor mode, evaluation, the Agents page, and the optional n8n integration.
8. Bots: Spot Grid, DCA, Rebalancing.
9. Parameter sweeps, bar magnifier, traditional markets.
10. Parity phase 2: Futures, OTO and OTOCO, take-profit orders, Futures Grid, TWAP and VP, bar replay.
11. Parity phase 3: Margin, funding arbitrage.

Why agent mode comes here: it reuses everything in steps 2 to 7 (wallets, sub-wallet reservations, the live matcher, risk stops, events, the web shell), and the limits and journal are proven with external drivers before the app calls a model itself.

Why this order: the exchange model is the hardest part to change later, because backtests, live runs, bots and manual trading all use it, so it comes first. The LLM backtest flow is still the success test, so it comes before the web app. Manual trading only needs the live matcher and the Spot page, so it comes right after live.

## 9. Metrics

Every metric is calculated for all trades and, when the strategy goes short, also for longs and shorts. The backend sends raw values. The web app formats and translates them (see [architecture.md](architecture.md#translation-and-themes)).

| Group | Metric | Definition |
|-------|--------|------------|
| Returns | Total return, final value | Change in equity over the run. |
| | Annual return | Compound annual growth rate: `(final / start)^(days per year / days) - 1`. |
| | Buy-and-hold return | Same period, holding the asset from the first open. |
| | Gross profit, gross loss | Sum of winning trades, sum of losing trades. |
| | Max run-up | Largest rise from a low to a later high in equity. |
| | Monthly and yearly returns | Table of returns per calendar month and year. |
| | Fees paid | Commission and slippage. |
| Risk | Annual volatility | Standard deviation of period returns times the square root of the periods per year. |
| | Max drawdown, drawdown duration | Largest fall from a peak, and the longest time below a peak. |
| | Sharpe ratio | Mean return divided by its standard deviation, annualised. |
| | Sortino ratio | Like Sharpe, but only losing periods count as risk. |
| | Calmar ratio | Annual return divided by max drawdown. |
| Trades | Trades, win rate, average win, average loss, win/loss ratio | Counts and averages per closed trade. |
| | Profit factor, expectancy per trade | Gross profit / gross loss, and average P&L per trade. |
| | Largest win and loss | Also as % of gross profit and gross loss. |
| | Average bars in trade | For wins and for losses. |
| | Worst losing streak | Longest run of losing trades. |
| Exposure | Time in the market, max position held | Share of candles with an open position, and the largest position. |
| Concentration | Outliers, outlier P&L | Trades beyond the outlier limit, and their share of the net profit. Warn if removing them turns the result negative. |
| Significance | Deflated Sharpe | Probability that the true Sharpe is above zero, given how many attempts were tried on this symbol and period. |
| | t-statistic, bootstrap interval | Whether the average trade differs from zero, and a 95% interval for the total return. Warn below 30 trades. |
| Benchmark | Alpha, beta, correlation | Against buy and hold of the same asset. |
| Live | Realised and unrealised P&L, APR, runtime | For live runs only. |

**About "Calmar":** it is the standard English name, not a translation error. Terry W. Young created it in 1991, and the name comes from his firm's newsletter, *CALifornia MAnaged accounts Reports*. Use "Calmar ratio" in full where there is room, and "ratio de Calmar" in Spanish. Young's original version used the last 36 months. Ours uses the whole run, so the tooltip should say so.

## 10. MCP tools

Each section of the app has its own tools. `get_guide` lists all of them with short examples, so the LLM does not need to know them in advance.

| Group | Tools |
|-------|-------|
| Guide | `get_guide` |
| Data and markets | `list_data`, `download_data`, `get_market` |
| Strategies | `validate_strategy`, `save_strategy` |
| Backtests | `run_backtest`, `get_run`, `list_runs`, `compare_runs`, `validate_on_holdout`, `run_sweep` |
| Live strategies | `start_live`, `get_live`, `stop_live` |
| Trading | `place_order`, `cancel_order`, `get_orders`, `get_positions`, `set_futures_settings` |
| Wallet | `get_wallet`, `transfer` |
| Bots | `start_bot`, `stop_bot` |
| Events | `get_events`, `set_alerts` |
| Agents | `get_briefing`, `start_agent`, `get_agent`, `stop_agent`, `log_decision` |

31 tools. `place_order`, `cancel_order` and `get_orders` take an optional `agent_id`, scoped by the agent limits. Rules:

- To change an order, cancel it and place a new one, as on Binance spot.
- **Only the person**, in the web app, can top up or reset wallets, change the holdout, reset the attempt counter, change live-run limits, set the model connection, or loosen agent limits. The LLM can read these values but not change them.
- Every tool returns a short summary first and details on request (principle 4).
