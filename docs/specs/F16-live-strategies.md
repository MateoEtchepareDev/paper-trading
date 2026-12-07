# F16 Live strategies, recovery and risk stops

Status: **done** (2026-12-08). Requirements: R13 (and R19 for reservations). Depends on F09, F14 and F15.

## Goal

The same strategy code that was backtested runs on live Binance prices with virtual money. The LLM (MCP) or the person (REST) can start, watch and stop it. A run survives sleep, restarts and lost connections, never processes a candle twice, and stops itself at a loss, a profit target or a price.

## Decisions

- **Decide on closed candles, fill on the live book.** The strategy's `on_candle` runs when a candle closes, as in backtests. Its orders go to the F14 book matcher and fill like the person's and the LLM's orders. This follows exchange-parity.md: live fills come from the live book. It replaces the "next candle's open" line in design.md (U10), which is updated when this feature is done.
  - **Consequence:** live results differ from the backtest by the spread, slippage and timing, which is the point of paper trading. The run's detail shows both.
- **Funds are reserved.** `start_live` reserves `quote` (and optionally `base`) from the spot wallet into a sub-wallet owned by the run (`Wallets.reserve`, F05). The run trades only from that sub-wallet, with its own `Account` (`owner_id = run id`; order source `strategy`, source id = run id). Stopping returns what is left to the spot wallet, in the assets it holds then. Reservations and releases are written to the ledger (F15).
- **One stream, many accounts.** `LiveMatchingService` gets one matcher per account (the paper account plus one per live run) and fans each book or trade event out to all of them, in a fixed order (the paper account, then runs by start time), so replays stay deterministic.
- **Closed candles by polling.** For each subscribed symbol and timeframe, the poller fetches the last closed candles with `fetch_ohlcv` 2 s after each candle boundary, retrying with backoff until the candle is there. Each candle is processed in **one SQLite transaction**: the run's `last_candle` time, the intents, the account changes from them, the equity point and the events. A candle at or before `last_candle` is skipped, so none is processed twice.
- **Recovery** (start-up, a time jump of more than two candles between polls, or a reconnect):
  - fetch the missed closed candles;
  - rebuild the strategy in a new sandbox session (warm-up from history), then **replay** the missed candles through `on_candle` with the intents dropped;
  - mark the account to the latest price and record a `gap` event (from, to, candles skipped);
  - resume. **No trades are invented for the gap**, and resting orders were frozen (F15 `matching_paused`).
- **Risk stops,** checked after every candle and on every trade price:
  - `stop_loss_pct`: the run's equity falls to `start × (1 − x%)` or below;
  - `take_profit_pct`: the equity reaches `start × (1 + x%)`;
  - `stop_below` and `stop_above`: the last price crosses a level.
  
  When one hits: cancel the run's orders, market-sell the base it holds (walking the book), stop the run with the reason, release the funds, and record a `risk_stop` event. Equity uses the run's sub-wallet only.
- **Limits.** At most `max_live_runs` (default 3) runs at once; more give `live_limit` with a hint. Changing the limit is for the person only (admin route). The person and the LLM can both stop any run.
- **Failures.** A strategy error (exception, timeout, memory) stops the run with status `failed` and the error (line and hint). Its open orders are cancelled and funds released; positions are kept, not sold.
- **Reported numbers.** Realised and unrealised P&L, return %, APR (return scaled to a year by runtime, shown only after 24 hours), runtime, max drawdown, fees, number of fills, and the backtest metrics (F07) on the live equity curve once there are 30 or more points. Live runs are kept in their own `live_runs` table, not in `runs` (they are not attempts).

## Files

```
backend/src/papertrading/domain/live/risk.py               # risk stop rules (pure)
backend/src/papertrading/domain/live/performance.py        # P&L, APR, runtime from the equity points and fills
backend/src/papertrading/application/live_control.py       # U10, U11, U12: start, list, get, stop; limits
backend/src/papertrading/application/live_runner.py        # one run: candle step, intents to the book matcher, risk checks
backend/src/papertrading/application/recovery.py           # U13
backend/src/papertrading/application/candle_poller.py      # closed candles per symbol and timeframe, time-jump detection
backend/src/papertrading/application/live_matching.py      # several accounts per stream
backend/src/papertrading/application/ports.py              # + LiveRunStore, ClosedCandleSource
backend/src/papertrading/adapters/outbound/storage/live_store.py    # migration 5
backend/src/papertrading/adapters/inbound/mcp/live_tools.py         # start_live, get_live, stop_live
backend/src/papertrading/adapters/inbound/rest/routes/live.py       # /api/live; admin: PUT /api/settings/live-limit
backend/src/papertrading/main.py                            # start recovery and pollers in the lifespan when runs exist
backend/tests/... (domain, application with fake clock, fake candles and ReplayStream, adapters, network, llm)
```

## MCP tools (20 in total)

| Tool | Arguments | Result summary |
|---|---|---|
| `start_live` | strategy or code, symbol, timeframe, quote, base?, params?, seed?, stop_loss_pct?, take_profit_pct?, stop_below?, stop_above? | `live run L-1a2b3c4d running: momentum@2 BTCUSDT 1m, reserved 100 USDT, stops: loss 5%, first candle at 12:34 UTC`, or the error with its hint |
| `get_live` | run_id? | without an id, one line per run; with one: status, runtime, equity and return against the start, realised and unrealised P&L, APR, drawdown, fees, open orders, the last 5 fills and events, the stops. At most 15 lines |
| `stop_live` | run_id, close? (default false) | the final numbers and the released funds. With `close=true`, the base is market-sold first |

REST: `POST /api/live`, `GET /api/live`, `GET /api/live/{id}` (with `/equity`, `/fills`, `/orders`, `/events`), `POST /api/live/{id}/stop`; admin: `PUT /api/settings/live-limit`.

## Tasks

1. Builder: domain rules, runner, poller, recovery, store, multi-account matching, tools and routes, with tests on a fake clock and fake candles.
2. Tester: restart and sleep scenarios, risk stops, reservation accounting and limits.
3. Lead: an LLM scenario on the local model.

## Acceptance criteria

- **AC1** With fake candles and a replay stream: a strategy's `on_candle` runs once per closed candle with the same context as in backtests. Its orders fill on the book under source `strategy` with the run id. The sub-wallet changes, the spot wallet does not, and the ledger reconciles.
- **AC2** Exactly once: candles delivered twice, out of order, or after a crash between processing and commit (a failing store) are processed exactly once. `last_candle` never moves back.
- **AC3** Recovery: stop the app for 7 candles, then restart. The strategy is rebuilt, the 7 missed candles are replayed without orders, a `gap` event is recorded, and the next live candle produces orders again. A time jump (a fake clock moved 1 hour) triggers the same path without a restart.
- **AC4** Risk stops: each of the four triggers stops the run with its reason, cancels its orders, sells the base, releases the funds and records the event. Equity counts only the run's sub-wallet.
- **AC5** Limits and failures: the 4th run gives `live_limit`. A run whose strategy raises at the 3rd candle is `failed` with line and hint, its orders are cancelled and its funds released. Another run keeps going.
- **AC6** Stop: `close=false` returns the assets as they are; `close=true` sells the base first. Both release everything, and the reservation is gone.
- **AC7** Two runs and the paper account on the same symbol get the same book events, and replays are deterministic.
- **AC8** (network) A built-in strategy that buys 15 USDT on its first candle and sells on its second runs live on BTCUSDT 1m. Two candles are processed, both orders fill on the live book, and the run is stopped cleanly. Under 4 minutes.
- **AC9** (llm) The local model gets: "Start the SMA cross example live on BTCUSDT 1m with 100 USDT and a 5% stop loss, then tell me its status." It ends with a running live run with a 100 USDT reservation and a 5% loss stop, and reports it correctly. The test stops the run afterwards.
- **AC10** All gates are clean. The architecture test passes.

## Progress

- 2026-12-08: spec written. Builder started.
- 2026-12-08: built. 1,022 tests pass, and 6 network tests. The builder fixed a failed strategy leaving its order `NEW`: the saved snapshot shared mutable orders.
  - Deviations, accepted: price stops are scheduled from the trade hook; stream reconnects do not trigger candle recovery, since candles come over REST; drawdown is negative (F07); the metrics are Sharpe, Sortino and drawdown.
- Fix round 1 (lead): `start_live` reserved funds and created the run in two transactions, so a crash between them left an orphan reservation. Now the run row is written first as `starting`, and recovery settles `starting` runs: it releases the funds with a ledger note and marks the run `failed` (`interrupted_start`). There are crash tests at each step. 1,025 tests pass.
- AC8, live BTCUSDT 1m: BUY 0.00031 at 47,402.12 (14.69 USDT), then SELL 0.0003 at 47,320.50 a candle later (the fee was in BTC, so the step-rounded remainder was 0.0003). Clean stop.
- AC9 passed on the first attempt (68 s, 5 calls). The model first used a made-up strategy name, got `strategy_not_found`, read the guide, saved the example, then started the run (100 USDT, 5% loss stop) and reported it. Transcript: [transcripts/F16-live-2026-12-08.log](transcripts/F16-live-2026-12-08.log). The `strategy_not_found` hint now also points to `get_guide(include_examples=true)`.
- Tester started.
- Tester (21 tests, 3 failing). These pass:
  - money over two runs and manual orders;
  - a 3-hour sleep: 180 candles replayed without orders, then one gap event;
  - limits, strategy errors and timeouts, and output limits.
  Bugs:
  - B1, critical: a crash between the paper release and the live stop save counted the base twice after restart.
  - B2: a failed stop save left the run stuck in a "No reservation exists" loop.
  - B3: equity stops were checked only at candle close, not on trade prices as the spec says.
- Fix round 2 (lead decisions):
  - Stop and start become ONE SQLite transaction across the paper and live stores (same database). Recovery is made idempotent for any mismatched run and reservation.
  - Equity stops are also checked on trades, at most once a second.
  - `stop_below`/`stop_above` on the wrong side of the price are rejected at start.
- 2026-12-08: fix round 2 done. Paper and live stores share one database transaction for stop and start. A failed commit rolls back and both stores reload, and the next check stops the run. Recovery fixes runs that are running without a reservation, and reservations left by stopped runs. Equity stops are checked on trades, at most once a second. The tester's 3 failing tests now pass; two expectations changed only as the decisions required (a rejection at start; a sale at the next bid after a failed save). 1,048 tests pass. AC8 rerun: BUY 0.00031 at 47,495.78, then SELL 0.0003 at 47,462.67. design.md U10 and U13 are updated. Done.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest backend/tests/application/test_f16_live.py backend/tests/application/test_f16_tester.py backend/tests/domain/live backend/tests/adapters/test_f16_mcp.py backend/tests/adapters/rest/test_f16_rest.py
uv run pytest -m network backend/tests/network/test_f16_live_network.py   # a real strategy on BTCUSDT 1m, about 2 min
uv run pytest -m llm -s backend/tests/llm/test_live_scenario.py           # the local model starts a live run
```

**How it was tested:**

- Builder tests for AC1 to AC10, and 21 tester tests on a fake clock, fake candles and the real recording.
- Money: two runs and manual orders on one symbol reconcile exactly. The spot wallet does not move while runs trade; each run's sub-wallet ledger nets to zero after release; no reservation is left.
- Exactly once: duplicate, shuffled and failed-save candles are each processed once.
- Recovery: a restart, and a 3-hour clock jump (180 candles replayed without orders, one gap event, normal trading after).
- Crash safety: crashes during start and during a risk stop leave the run fully stopped or still running, never half. Base is never counted twice. Mismatched states are settled at recovery.
- Risk stops: loss, profit and both price levels, on candle close and on trade prices; bad levels are rejected at start.
- Limits: 3 runs; failed and starting runs do not hold a slot; the limit is admin-only.
- Strategy errors and timeouts: the run fails with line and hint, orders are cancelled, funds released, and other runs keep going.
- Live Binance (AC8): BUY 0.00031 BTC, then SELL 0.0003 a candle later, on the live book.
- LLM (AC9): the local model started the SMA cross example live with 100 USDT and a 5% stop, and reported it. Transcript: [transcripts/F16-live-2026-12-08.log](transcripts/F16-live-2026-12-08.log).
- 1,048 tests pass; ruff and pyright are clean.

**Known limits and notes:**

- Live fills include the real spread and slippage, so live results differ from the backtest.
- Candles come by polling REST 2 s after each close; a stream reconnect does not trigger candle recovery (not needed).
- APR is shown after 24 hours of runtime.
- The metrics on live runs are Sharpe, Sortino and drawdown (30 or more points).
- Live runs are not attempts, so they do not count in F12.
