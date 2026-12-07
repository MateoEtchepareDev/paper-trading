# F14 Live order book stream and matcher

Status: todo. Requirements: R20 (and R17 for the order types). Depends on F03, F05 and F08.

## Goal

Live paper orders fill the way they would on Binance spot at that moment: market orders against the real public order book levels, and resting limits when the market trades through them. The same `Account` and order model are used as in backtests; only the matcher changes. Orders and wallets through MCP and REST come in F15, and live strategies in F16.

## Decisions

- **Pure, deterministic matcher.** `BookMatcher` lives in the domain and gets events (book snapshots and public trades, with exchange timestamps). The same event sequence always gives the same fills. That lets tests replay recorded streams.
- **Market orders walk the book.** A buy takes the ask levels from the best one up, a sell the bid levels down. There is **one `Fill` per level touched**, like Binance's `fills` array, all as taker. A `quoteOrderQty` buy spends quote level by level, and the last level's quantity is rounded down to the step. If the 20 levels are not enough, the remainder fills at the last level's price plus the slippage setting (default 2 bps) and the event notes `book_depth_exceeded`.
- **When a market order fills.** It fills at once against the latest book if that book is at most `max_book_age_ms` old (default 2,000). Otherwise it fills at the next book update. If none arrives within 10 s, it is expired with `no_market_data` and a hint.
- **Marketable limit orders** (a buy at or above the best ask, a sell at or below the best bid) take liquidity as taker, walking levels up to the limit price. Then, depending on the time in force:
  - GTC: the rest rests.
  - IOC: the rest is expired.
  - FOK: the whole order is expired unless the levels up to the limit can fill all of it (Binance: `EXPIRED`, no fills).
  - `LIMIT_MAKER` that would take is rejected with Binance's `-2010` "Order would immediately match and take." (as `rules.would_take`).
- **Resting limits fill as maker at their price.** They fill when a public trade prints strictly through them (a buy when the trade price is below the limit, a sell when it is above), for at most that trade's quantity, so partial fills happen. They also fill when the book crosses them: the best ask is strictly below a buy limit, or the best bid strictly above a sell limit. Then they fill for the quantity on the levels strictly better than the limit. A touch at exactly the limit price does not fill (the queue position is unknown; documented as slightly optimistic).
- **Stops trigger on the last trade price** (Binance spot): SELL `STOP_LOSS` and BUY `TAKE_PROFIT` when last ≤ stop; SELL `TAKE_PROFIT` and BUY `STOP_LOSS` when last ≥ stop. Then:
  - `*_LIMIT` types place their limit at the trigger. It may take at once, as above.
  - Market types walk the book.
  - Trailing stops track the best trade price since activation (`stop_price` as the activation price if set) and trigger after a retrace of `trailing_delta` bips.
- **OCO** works as in F05: when one leg fills or triggers, the other is expired first.
- **The stream** uses `ccxt.pro`: `watch_order_book(symbol, limit=20)` and `watch_trades(symbol)` per symbol, subscribed only while a symbol has open orders or watchers. It reconnects with backoff from 1 s to 30 s. A symbol with no update for 10 s is reported `stale`; orders are not filled from a stale book.
- **No look-ahead or double counting.** Each public trade is used once per order. An order placed at time `t` only matches events with exchange time `> t`, except a market order against the latest fresh book.

## Files

```
backend/src/papertrading/domain/exchange/book.py          # OrderBook (20 levels), PublicTrade, helpers (walk, cross)
backend/src/papertrading/domain/exchange/book_matcher.py  # BookMatcher(account, settings): place-time matching, on_book, on_trade, on_tick (timeouts)
backend/src/papertrading/application/ports.py             # + MarketStream (subscribe, unsubscribe, events: async iterator), StreamStatus
backend/src/papertrading/application/live_matching.py     # LiveMatchingService: latest book per symbol, feeds the matcher, subscription refcount, stale tracking
backend/src/papertrading/adapters/outbound/market_data/ccxt_stream.py   # ccxt.pro adapter with reconnect
backend/src/papertrading/adapters/outbound/market_data/replay_stream.py # MarketStream from a JSONL recording (tests and later Bar replay)
scripts/record_stream.py                                  # record N seconds of book and trades to JSONL
backend/tests/fixtures/streams/btcusdt_60s.jsonl          # one real recording (keep it under 2 MB)
backend/tests/domain/exchange/test_book_matcher.py
backend/tests/application/test_live_matching.py
backend/tests/network/test_live_stream.py                 # marked network
```

## Interfaces

- `OrderBook(symbol, time, bids: tuple[(price, qty)...], asks: ...)`: Decimal prices and quantities, best first, at most 20 levels each.
- `PublicTrade(symbol, time, price, qty, taker_side)`.
- `BookMatcher.place(req, now) -> Order` places through the `Account`, then matches at once if possible. `on_book(book) -> list[Fill]`, `on_trade(trade) -> list[Fill]`, `on_tick(now) -> list[Order]` (expiries). `drain_events()` passes the account's events through, plus `book_depth_exceeded` and `no_market_data`.
- `MarketStream`: `async subscribe(symbol)`, `async unsubscribe(symbol)`, `events() -> AsyncIterator[OrderBook | PublicTrade | StreamStatus]`.
- `LiveMatchingService`: `place`, `cancel`, `open_orders`, `latest_book(symbol)`, `status(symbol)`, `run()` (consumes the stream; started in the app lifespan only when something subscribes).

## Tasks

1. Builder: book, matcher (most of the work), service, both stream adapters, the recorder and one recording, with tests.
2. Tester: hand-built scenarios against Binance's documented behaviour, and a replay of the real recording.

## Acceptance criteria

- **AC1** Market buy and sell walk the levels: per-level fills, VWAP, taker fees in the right asset, `quoteOrderQty`, depth exceeded with the note, and no fill from a stale book.
- **AC2** Marketable limits: GTC takes, then the rest rests; IOC expires the rest; FOK all or nothing; `LIMIT_MAKER` that would take gives -2010.
- **AC3** Resting limits: a trade strictly through gives a partial maker fill of the trade size; a touch at the limit gives no fill; a crossed book fills from the better levels; a trade before the order's time is ignored; each trade is used once.
- **AC4** Stops and trailing stops trigger on the last trade price as in the table, with limit and market behaviour; OCO expires the sibling.
- **AC5** Market orders: an old book waits for the next update; no update in 10 s expires with `no_market_data`.
- **AC6** Determinism: replaying the recording twice with the same orders gives identical fills. The recording replay (60 s of BTCUSDT) with a market buy, a limit near the touch and a stop runs without errors, and the balances reconcile (locked plus free equals the starting value, give or take fees and fills).
- **AC7** (network) The live stream for BTCUSDT gives book updates at least once a second for 20 s. A 0.0002 BTC market buy against the live book fills at prices between the best ask and the 20th level. Unsubscribing stops the updates.
- **AC8** All gates are clean. The architecture test passes (no `ccxt` in the domain or application).

## Progress

- 2026-12-07: spec written.

## Result

_Not finished._
