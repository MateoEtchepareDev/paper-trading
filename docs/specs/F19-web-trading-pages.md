# F19 Web: Markets, Spot, Wallet, Orders, Alerts, Settings

Status: todo. Requirements: R14, R17, R18 (and R16 for the Alerts page). Depends on F15, F17 and F18.

## Goal

The person can practise here the same way they would on Binance: find a market, read the chart, the book and the trades, place every spot order type the app supports, and follow orders, fills, wallet and alerts. These are the Binance-parity pages in phase 1 (`docs/exchange-parity.md`). The layout and words follow Binance, so moving to the real exchange feels familiar; the brand, colours and name are the app's own (F18).

## Decisions

- **Backend additions** (small, REST only; MCP unchanged):
  - `GET /api/markets/tickers?quote=USDT&search=&limit=200` returns symbol, last price, 24-hour change %, high, low and quote volume. It comes from the F15 `TickerService`, cached for at most 10 s.
  - `GET /api/markets/{symbol}/trades?limit=50`: recent public trades.
  - `GET /api/markets/{symbol}/candles?timeframe=1m|5m|15m|1h|4h|1d&limit=500` (at most 1,000) comes from the exchange's candles, cached by timeframe for one candle length. It never writes into the backtest data store.
  - `GET /api/settings` gains `fees` (`use_bnb`, the maker and taker rates in use). `PUT /api/settings/fees` with `{use_bnb}` is person-only, like the other settings. Fee tiers stay at the symbol's standard rates. Custom fee rates are not offered, so paper fees match a new Binance account.
  - All new routes go through the host and origin checks and have error codes with hints.
- **Live data on the pages:**
  - The book and trades are polled every 1 s, and the tickers every 5 s, only while the page is visible.
  - Orders, fills, wallet and positions refresh from the F18 event stream (cache invalidation) and on focus. There is no extra websocket.
- **Charts:** TradingView Lightweight Charts (Apache 2.0), with its attribution link on the chart as its licence asks.
  - A candle chart with volume and a timeframe switch. Filled orders are markers, and open orders are price lines.
  - It uses theme tokens, so it follows light and dark mode.
- **Pages:**
  - **Markets:** a sortable table (symbol, price, 24-hour change, high, low, volume) with search, a quote filter (USDT, FDUSD, BTC) and favourites (star, saved in the browser). A row opens Spot for that symbol.
  - **Spot** (`/spot/:symbol`, default BTCUSDT):
    - A header with the price and 24-hour statistics.
    - The chart, and the order book (20 levels a side, with a spread row; clicking a price fills the form).
    - Recent trades.
    - An order form with Buy and Sell, in tabs: Limit, Market, Stop-Limit, Trailing Stop and OCO. It has an amount slider (25, 50, 75 and 100 % of the free balance, rounded down to the step), a total in the quote asset, the free balance, and the estimated fee.
    - Below: tabs for open orders (with cancel and cancel all), order history and trade history, for this symbol or all.
    - Before placing an order the form checks tick, step, minimum quantity and minimum notional, with the same messages as the backend, which stays the authority.
    - An optional confirmation dialog, turned on in Settings and saved in the browser.
  - **Wallet:**
    - The spot and live-run sub-wallets, each asset with free, locked and an estimated USDT value.
    - The total balance.
    - Top-up and reset (person-only; reset asks to type RESET).
    - The ledger with filters and paging.
    - Transfer is shown only between wallets that exist now; futures come in F25.
  - **Orders:** tabs for open orders, order history, trade history and transaction history (the ledger: fees, transfers and live reservations). Each has filters (symbol, side, type, status, dates) and CSV export of the shown rows.
  - **Alerts:**
    - Price alerts: list, create (symbol, condition, value, once or repeat, cooldown) and delete, with the backend's limits and hints.
    - The event feed (F17), with kind and severity filters and "load more" by cursor.
    - The notify rule: kinds and minimum severity.
  - **Settings:**
    - Theme, language, order confirmations, browser notifications;
    - fee settings (use BNB);
    - holdout percent, reset attempts and live-run limit (person-only, F12 and F16);
    - webhook URL (person-only; shown as its host only, with set and delete).
- **Accuracy:**
  - Money is never computed with JavaScript floats. Amounts from the API are decimal strings, kept as strings, and formatted with `Intl` from the string (a small decimal helper for steps, slider amounts and totals).
  - A test feeds values such as `0.1 + 0.2` and 18-digit amounts.
- **Errors:** the backend's code is translated, with the hint shown under it (F18 `errors.ts`). The order form shows the error next to the field the backend names.

## Files

```
backend/src/papertrading/adapters/inbound/rest/routes/markets.py     # + tickers, trades, candles
backend/src/papertrading/adapters/inbound/rest/routes/settings.py    # + fees
backend/src/papertrading/application/{tickers,market_view,settings}.py  # as needed
backend/tests/adapters/rest/test_f19_rest.py
web/src/pages/{Markets,Spot,Wallet,Orders,Alerts,Settings}.tsx
web/src/components/{CandleChart,OrderBook,RecentTrades,OrderForm,OrdersTabs,PositionsTable,TickerHeader,ConfirmDialog,DataTable}.tsx
web/src/money/decimal.ts                # string decimal helpers: compare, add, multiply by percent, round to step
web/src/api/schema.d.ts, openapi.json   # regenerated
web/tests/*.test.tsx, web/e2e/trading.spec.ts
```

## Tasks

1. Builder: backend additions, the six pages and their components, and tests.
2. Tester: in the browser against the real backend with a fake or recorded market (so no internet in tests), plus one network check.

## Acceptance criteria

- **AC1** Backend: the tickers, trades, candles and fee routes return the documented shapes and are cached as stated. Bad symbols, timeframes and limits give codes with hints. Fee settings are admin-only and change the fee on the next fill.
- **AC2** Markets: search, quote filter, sorting by every column, and favourites that survive a reload. A row opens Spot.
- **AC3** Spot: the chart draws candles and switches timeframe. The book shows 20 levels a side, sorted, with the spread; clicking a level fills the price. Trades update. A filled order appears as a marker, and an open one as a line.
- **AC4** Order form:
  - Each of the five types can be placed and shows up in open orders or history with the right fields.
  - The slider gives the step-rounded amount from the free balance.
  - Local checks match the backend for tick, step, minimum quantity and minimum notional.
  - A backend error is shown with its hint at the field.
  - Cancel and cancel all work.
  - The confirmation dialog appears only when turned on.
- **AC5** Wallet and Orders:
  - The balances match `GET /api/wallet` exactly, as strings.
  - Top-up and reset are person-only, and reset needs RESET typed.
  - The ledger and the four order tabs page and filter correctly.
  - The CSV matches the shown rows.
- **AC6** Alerts: create, list and delete with the limits enforced; the feed loads more by cursor without gaps; the notify rule saves.
- **AC7** Settings: each control saves and survives a reload. Person-only controls are disabled without admin. The webhook shows its host only.
- **AC8** Live behaviour: a fill from the backend (a resting limit crossed by the market) updates open orders, history, wallet and the chart marker without a reload, within 2 s of the event.
- **AC9** Accessibility, language and themes:
  - axe finds 0 violations on all six pages in both themes;
  - everything works by keyboard (the order form, tabs and dialogs);
  - there is no raw text, and the Spanish pages show no English;
  - numbers are formatted per language.
- **AC10** The web gates and backend gates pass; the gzipped JS stays under 400 KB.

## Progress

- 2026-12-08: spec written.

## Result

_Not finished._
