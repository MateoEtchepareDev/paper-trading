# F15 Paper orders and wallets through MCP and REST

Status: **done** (2026-12-08). Requirements: R17, R18, R19 (and R20 through F14). Depends on F05, F11, F13 and F14.

## Goal

The person (REST, later the web app) and the LLM (MCP) trade the same virtual Binance spot account. The orders fill live against the real order book (F14) and are saved, so the account survives a restart. Wallets hold free and locked balances, support transfers, and keep a transaction history.

## Decisions

- **One live account, saved in SQLite.** The tables are `wallet_balances` (wallet, asset, free, locked), `paper_orders` (with source and source id), `paper_fills` and an append-only `ledger`. The ledger records every balance change: trade, fee, transfer, top-up, reset, reservation and release. Each fill, with its balances, order update and ledger rows, is written in **one transaction**. If the write fails, the in-memory state is rolled back from the database, so memory and disk never disagree.
- **Wallets.** `spot` and `futures` (futures is used from F25; it holds balances and transfers now). Initial balances come from the setting `initial_balances` (default `{"USDT": 10000}` in spot), applied once when the database is new.
  - Transfers between spot and futures are allowed for the LLM, as on Binance.
  - **Top-up and reset are for the person only** (admin token on REST; no MCP tool). Reset cancels all open paper orders first.
- **Order sources.** MCP orders are `llm`, REST orders `manual`, and F16/F21 add `strategy` and `bot` with their ids. Every list shows the source.
- **Sizes.** `quantity`, `quote` (market buy: `quoteOrderQty`; **market sell too**, as on Binance: the quote amount to receive, sized from the bid levels), or `percent` of the free balance (quote for buys, base for sells), rounded down to the step. A size below the filters gives Binance's error with the smallest valid size in the hint.
- **Order types now:** MARKET, LIMIT, LIMIT_MAKER, STOP_LOSS, STOP_LOSS_LIMIT, TAKE_PROFIT, TAKE_PROFIT_LIMIT, trailing stops and OCO, with GTC, IOC and FOK. To change an order: cancel it and place a new one (Binance spot).
- **Binance limits:** at most 200 open orders per symbol (`MAX_NUM_ORDERS`) and 5 open stop or trailing orders per symbol (`MAX_NUM_ALGO_ORDERS`), with Binance's `-2010` messages. These are added to the symbol rules (F03), so backtests apply them too.
- **Restart.** Open orders are loaded and matching resumes from the first new book or trade. **Nothing is filled for the time the app was down.** A `matching_paused` event records the gap (from, to) and shows in `get_orders` and in the transaction history.
- **Positions (spot).** For each asset other than the quote assets: the quantity (free plus locked), the average cost from the fills (weighted; reset when the holding goes to dust), the last price, the value, and the unrealised P&L. The realised P&L per sell goes to the ledger.
- **Market view (`get_market`).** With a symbol, it shows last price, 24-hour change, high, low and volume (CCXT `fetch_ticker`, cached for 2 s), the best 5 levels per side (the stream, or a REST `fetch_order_book` when not subscribed), the last 5 trades, the filters and fees. Without one, it shows the top 20 USDT markets by 24-hour quote volume (cached for 60 s).
- **Short outputs for MCP** (principle 4); REST returns full JSON.

## Files

```
backend/src/papertrading/domain/exchange/rules.py        # + MAX_NUM_ORDERS, MAX_NUM_ALGO_ORDERS; SELL quoteOrderQty
backend/src/papertrading/domain/exchange/account.py      # + SELL quoteOrderQty lock; ledger entries out of apply_fill
backend/src/papertrading/domain/exchange/book_matcher.py # + SELL quoteOrderQty walk
backend/src/papertrading/domain/exchange/positions.py    # average cost and P&L from fills
backend/src/papertrading/application/ports.py            # + TradingStore, TickerSource
backend/src/papertrading/application/trading.py          # U17, U18: place, cancel, cancel_all, orders, fills, positions
backend/src/papertrading/application/wallets.py          # U19: wallet, transfer, top_up and reset (person), ledger
backend/src/papertrading/application/markets.py          # U16
backend/src/papertrading/adapters/outbound/storage/trading_store.py   # SQLite, migration 3
backend/src/papertrading/adapters/outbound/market_data/ccxt_ticker.py # fetch_ticker, fetch_tickers, fetch_order_book, cached
backend/src/papertrading/adapters/inbound/mcp/tools.py   # + get_market, place_order, cancel_order, get_orders, get_positions, get_wallet, transfer
backend/src/papertrading/adapters/inbound/rest/routes/{markets,orders,wallet}.py
backend/src/papertrading/main.py                         # start live matching when open orders exist or on demand
backend/tests/... (domain, application with ReplayStream, adapters, rest, network, llm)
```

## MCP tools (17 in total)

| Tool | Arguments | Result summary |
|---|---|---|
| `get_market` | symbol? | as above, at most 15 lines |
| `place_order` | symbol, side, type?, quantity/quote/percent, price?, stop?, take_profit?, trailing_bips?, tif? | `order 1234 NEW LIMIT BUY 0.01 BTCUSDT @ 95000 (locked 950 USDT)`, or the fills (`FILLED 0.01 @ 96012.3 avg, 2 fills, fee 0.00001 BTC`), or Binance's error and hint |
| `cancel_order` | symbol, order_id, or `all=true` | the cancelled orders and the released funds |
| `get_orders` | status (`open`, `history`, `trades`), symbol?, limit, offset | one line per order or fill, with the source |
| `get_positions` | none | one line per asset: quantity, average cost, last price, value, unrealised P&L; a total line |
| `get_wallet` | wallet? (`spot`, `futures`), history? | free and locked per asset with a value in USDT; with `history=true`, the last 20 ledger lines |
| `transfer` | asset, amount, from, to | the new balances |

REST: `GET /api/markets`, `GET /api/markets/{symbol}`; `POST /api/orders`, `DELETE /api/orders/{id}`, `DELETE /api/orders?symbol=`, `GET /api/orders` (with the same filters), `GET /api/fills`, `GET /api/positions`; `GET /api/wallet`, `GET /api/wallet/ledger`, `POST /api/wallet/transfer`; **admin:** `POST /api/wallet/top-up` and `POST /api/wallet/reset`.

## Tasks

1. Builder: domain additions, store, services, tools, routes and wiring, with tests (most on `ReplayStream` and fakes).
2. Tester: money reconciliation over many orders and a restart, and the person-only rules.
3. Lead: a second LLM scenario on the local model.

## Acceptance criteria

- **AC1** Through MCP with a replay stream, on BTCUSDT:
  - a market buy by `quote`, a resting limit that later fills partially, a stop-limit, an OCO and a trailing stop all behave as in F14;
  - every fill appears in `get_orders(trades)`, `get_positions` and the ledger;
  - free plus locked plus fees reconcile with the ledger, to the step.
- **AC2** A SELL MARKET with `quote` receives at most that quote amount (rounded down to the step) and walks the bids; percent sizes use the free balance.
- **AC3** Limits: the 201st open order and the 6th stop on a symbol are rejected with Binance's messages. This also holds in backtests (F06 engine test).
- **AC4** Restart: with open orders and partial fills, rebuilding the app on the same folder restores balances, locks, orders and fills exactly. Matching resumes on the next event, and `matching_paused` is recorded. A crash between the fill and the write (simulated with a store that fails) leaves memory and disk equal.
- **AC5** Wallets: transfers move free funds only (a locked amount cannot be transferred: Binance error with a hint). Top-up and reset need the admin token on REST and are not MCP tools. Reset cancels open orders and is in the ledger.
- **AC6** REST and MCP parity for orders, positions and wallet. The source is `manual` for REST and `llm` for MCP.
- **AC7** (network) Through MCP against live Binance: a 10 USDT market buy fills inside the live book; a limit buy 5% below the market stays `NEW`, then is cancelled; the wallet reconciles.
- **AC8** (llm) The local model gets: "Buy 50 USDT of BTC at market, place a stop-loss 3% below the fill price for the whole position, then show me my wallet and open orders." It ends with a filled buy and an open STOP_LOSS of the right quantity and price (within the tick), and reports them correctly. Up to 3 attempts; the transcript is attached.
- **AC9** All gates are clean. The architecture test passes.

## Progress

- 2026-12-07: spec written. Builder started.
- 2026-12-07: built, then fix round 1 closed the gaps:
  - a ticker, the top 20 markets and the last trades in `get_market`;
  - trailing and crossed state persist (migration 4);
  - the order limits are tested in backtests;
  - `matching_paused` is in events and the ledger.
  974 tests pass, and the network tests pass 5 of 5.
- The lead wrote `backend/tests/llm/test_trading_scenario.py` (AC8). It checks the orders in the app's database after the run. Its first run exited 0; transcript: [transcripts/F15-trading-2026-12-07.log](transcripts/F15-trading-2026-12-07.log). The model's first stop used a quantity off the step and got an error, then it rounded and placed the stop.
- 2026-12-08: the tester was restarted after the usage limit. 13 tests pass:
  - 50 seeded orders over the recording reconcile exactly with the ledger, as do fees and positions;
  - a restart halfway, and the failing store, leave memory equal to disk;
  - the wallet rules and person-only top-up and reset hold, percent sizes are correct, and the output limits hold.
  Findings fixed by the lead:
  - An OCO pair's shared lock was reported on both legs, so open-order locks summed to 405.20 against 271.08 held. Now it is reported once, on the first open leg, and the tester's check is tightened to an exact sum.
  - `matching_paused` "from" was the last saved change. `last_seen` is now saved at least every 10 s while orders are open.
  - The `insufficient_balance` hint now suggests `percent=100`. In the first LLM run, the model needed two retries to size its stop.
  Accepted: an unknown asset in a transfer reports `insufficient_balance` ("free is 0 FOO"), as Binance does.
- The rerun still needed two retries: the model copied the exact free amount, which is off the step. So a filled buy's result now ends with `now free: 0.00104895 BTC; to sell all of it use quantity 0.00104 (rounded down to the step) or percent=100`. Third run: 4 calls, no errors, 38 s. Done.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest backend/tests/application/test_f15_paper.py backend/tests/application/test_f15_tester.py backend/tests/adapters/test_f15_mcp.py backend/tests/adapters/rest/test_f15_rest.py backend/tests/adapters/rest/test_f15_tester_rest.py
uv run pytest -m network backend/tests/network                     # live Binance orders, ticker
uv run pytest -m llm -s backend/tests/llm/test_trading_scenario.py  # the local model trades through MCP
```

**How it was tested:**

- Builder tests for AC1 to AC9, and 13 tester tests.
- Money: 50 seeded orders of every kind, replayed over the real recording, reconcile exactly. For each asset the ledger equals free plus locked; ledger fees equal fill commissions; open-order locks sum to the wallet's locked balance; there are no negative balances.
- Restart halfway: state is identical, including partial fills and a trailing peak, and `matching_paused` is recorded. A store failing on the 12th fill write leaves memory equal to disk.
- Wallet rules and the person-only top-up and reset (401 without the admin token; no MCP tool). Percent sizes never overspend and leave only dust below one step.
- Binance limits (200 orders and 5 stops per symbol) are enforced live and in backtests. A SELL MARKET by `quote` walks the bids.
- Live Binance: a 10 USDT market buy filled at the book; a limit 5% below stayed `NEW` and was cancelled, releasing its exact lock; the ticker and top 20 markets work.
- AC8: the local qwen3.5:27b bought 50 USDT of BTC, placed a 3% stop for the whole position and reported the wallet and orders. The database confirmed it. The final run took 4 calls and 38 s with no errors. Transcripts: [first run](transcripts/F15-trading-2026-12-07.log), [final run](transcripts/F15-trading-2026-12-08.log).
- 987 tests pass; ruff and pyright are clean.

**Known limits and notes:**

- The first order on a symbol may wait up to 8 s for the websocket book.
- Fills are slightly optimistic, as stated in F14.
- The futures wallet only holds balances and transfers until F25.
- An unknown asset in a transfer reports `insufficient_balance`.
