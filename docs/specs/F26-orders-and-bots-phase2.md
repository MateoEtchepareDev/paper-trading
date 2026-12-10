# F26 OTO, OTOCO, take-profit orders, Futures Grid, TWAP and VP

Status: done. Requirements: R17, R22 ([exchange-parity.md](../exchange-parity.md) "Order types" and "Trading bots"). Depends on F14 (order book matcher), F15 (manual trading), F21 (bots), F25 (futures).

## Goal

The phase-2 order types and bots from the parity table, with Binance's rules, so a trader finds the same orders and bots here as on Binance:

- spot OTO and OTOCO order lists;
- futures take-profit orders, TP/SL attached to an order or a position, and GTD;
- the Futures Grid, TWAP and VP bots.

The person (web) and the LLM (MCP) use the same API. Everything can be backtested where a backtest makes sense.

## Binance rules used (checked 2026-12-10)

Sources:

- [Spot trading endpoints](https://developers.binance.com/docs/binance-spot-api-docs/rest-api/trading-endpoints) and the [spot REST docs on GitHub](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md);
- [USDⓈ-M futures New Order and New Algo Order](https://developers.binance.com/docs/derivatives/usds-margined-futures/trade/rest-api);
- [futures TWAP and VP](https://developers.binance.com/docs/algo/future-algo/Time-Weighted-Average-Price-New-Order) and [spot TWAP and VP](https://developers.binance.com/docs/algo/spot-algo/Time-Weighted-Average-Price-New-Order);
- the Futures Grid FAQ pages: [What Is Futures Grid Trading?](https://www.binance.com/en/support/faq/what-is-futures-grid-trading-f4c453bab89648beb722aa26634120c3), [Long/Short Grid](https://www.binance.com/en/support/faq/what-is-long-short-grid-trading-904e47602a3941b99e960a31e152a986), [Academy guide](https://www.binance.com/en/academy/articles/step-by-step-guide-to-grid-trading-on-binance-futures).

Pages were read through a summariser. Re-check values in the Binance UI when the web form is built.

### Spot OTO and OTOCO

- **OTO:**
  - a **working** order (`LIMIT` or `LIMIT_MAKER`) and one **pending** order;
  - the pending type is one of `LIMIT, MARKET, STOP_LOSS, STOP_LOSS_LIMIT, TAKE_PROFIT, TAKE_PROFIT_LIMIT, LIMIT_MAKER`;
  - a MARKET pending order with a quote quantity is not supported.
- **OTOCO:**
  - a working order (`LIMIT` or `LIMIT_MAKER`) and a pending OCO pair;
  - **pending above:** `LIMIT_MAKER`, `TAKE_PROFIT`, `TAKE_PROFIT_LIMIT`, `STOP_LOSS` or `STOP_LOSS_LIMIT`, as the spot OCO `aboveType` allows;
  - **pending below:** `STOP_LOSS`, `STOP_LOSS_LIMIT`, `TAKE_PROFIT` or `TAKE_PROFIT_LIMIT`.
- **When the pending orders are placed:** only when the working order is **fully filled**. A partial fill places nothing.
- **Cancel rules:**
  - Cancelling the working order before it fills cancels the whole list.
  - Once the pending orders are live, an OTOCO's pending pair behaves as an OCO: when one fills or is cancelled, the other is cancelled.
- **Order counts:** an OTO counts 2 orders, and an OTOCO counts 3, toward `MAX_NUM_ORDERS`. The list reports `contingencyType` `OTO`.
- **Spot time in force:** only `GTC`, `IOC` and `FOK`. **Spot has no GTD.**

### Futures conditional orders and GTD

- **Types:** `STOP`, `STOP_MARKET`, `TAKE_PROFIT`, `TAKE_PROFIT_MARKET` and `TRAILING_STOP_MARKET`.
- **Triggers** (the latest price is the mark or last price per `workingType`, `CONTRACT_PRICE` by default):
  - **STOP / STOP_MARKET:** BUY when latest ≥ trigger; SELL when latest ≤ trigger.
  - **TAKE_PROFIT / TAKE_PROFIT_MARKET:** BUY when latest ≤ trigger; SELL when latest ≥ trigger.
  - **TRAILING_STOP_MARKET:**
    - `activatePrice` defaults to the latest price; `callbackRate` is 0.1 to 20 (%).
    - It is refused with -2021 "Order would immediately trigger." when the activation is already crossed: a BUY needs an activation below latest, a SELL one above.
- **`closePosition=true`:**
  - only with `STOP_MARKET` or `TAKE_PROFIT_MARKET`;
  - closes the whole position when it triggers;
  - can't be combined with `quantity` or `reduceOnly`;
  - in hedge mode, a BUY can't use positionSide LONG and a SELL can't use SHORT.
- **Other parameters:**
  - `reduceOnly` can't be sent in hedge mode, nor with `closePosition`;
  - `positionSide` is required in hedge mode;
  - `priceProtect` is optional (MARK vs CONTRACT within the symbol's `triggerProtect`).
- **GTD:**
  - the futures time in force is GTC, IOC, FOK, GTX or GTD;
  - `goodTillDate` is required with GTD, and its milliseconds are dropped;
  - it must be more than 600 s ahead of now and before 253402300799000;
  - the order expires at that time.
- **TP/SL attached to an order or a position** (the parity row): Binance's UI places them as separate reduce-only `TAKE_PROFIT_MARKET` and `STOP_MARKET` orders with `closePosition`. For an order, they are placed when the order fills; for a position, they are placed at once.

### TWAP and VP (algo orders)

- **Futures TWAP:**
  - `symbol`, `side`, `quantity`, and `duration` 300 to 86,400 s;
  - optional `positionSide`, `reduceOnly` (not in hedge mode, nor when opening), and `limitPrice` (market if omitted);
  - notional above 1,000 USDT; at most 50 M (BTCUSDT), 25 M (ETHUSDT) or 5 M (others);
  - `quantity × 60 / duration` must be above `minQty` (one slice a minute);
  - at most **30** open algo orders.
- **Futures VP:**
  - `symbol`, `side`, `quantity`, and `urgency` `LOW`, `MEDIUM` or `HIGH`;
  - optional `positionSide`, `reduceOnly` and `limitPrice`;
  - notional above 10,000 USDT; at most **10** open.
- **Spot TWAP:** `duration` 300 to 86,400 s; optional `limitPrice`; at most 20 open.
- **Spot VP:**
  - `urgency`; optional `vpTimeLimit` 300 to 86,400 s (default 86,400);
  - no price; notional at least 1,000 USDT.
- **Statuses:** `WORKING`, `CANCELLED` and `EXPIRED`, plus `FINISHED` (our name for done). Sub-orders are IOC.
- Binance does not publish the participation rate of each urgency. See Decisions.

### Futures Grid

- **Modes:**
  - **Neutral:** starts flat. A sell above the price opens a short; a buy below opens a long.
  - **Long:** opens an initial long for the grid levels above the price, then trades the grid long.
  - **Short:** opens an initial short for the levels below, then trades short.
- **Settings:**
  - lower and upper price; number of grids, 2 to 169 (sources disagree; we use 169);
  - arithmetic or geometric spacing; leverage; investment (initial margin, USDT);
  - optional trigger price;
  - an upper and lower stop price, named by mode: neutral stop top and bottom; long take profit and stop loss; short stop loss and take profit.
- Binance's AI parameters are not copied: they are suggestions, not rules.

## Decisions

- **VP participation** (our choice, as Binance doesn't publish it): every minute, VP sends one IOC slice sized at a share of the last minute's public traded volume.
  - The share is 5% (LOW), 10% (MEDIUM) or 20% (HIGH).
  - Each slice is capped at the quantity left.
  - LOW posts at the best bid (buy) or best ask (sell), as a maker IOC that fills only against trades that cross it. MEDIUM sends IOC at mid. HIGH sends IOC at the opposite best price.
  - In a backtest, candle volume is the traded volume, filled by the candle matcher's rules.
- **TWAP:** `ceil(duration / 60)` equal slices, one a minute, each an IOC limit at `limitPrice`, or a market order when there is none. A slice that doesn't fill carries its quantity to the next. Whatever is left at the end expires (status `EXPIRED`, with the executed quantity kept).
- **Where they live:** TWAP and VP are **algo orders** in the order service (live) and the engine (backtest), not sandbox strategies. They are exposed as orders, `place_algo_order` and `cancel_algo_order`, and their sub-orders carry the algo id as source. The Bots page lists them under Bots, as Binance does.
- **Futures Grid** is a bot template like F21's Spot Grid (`bot.futures_grid`). It runs on futures live (F25), with leverage and the margin it reserves from the futures wallet. Its backtest uses the F25 futures engine (liquidation and funding included). On liquidation, the bot stops.
- **OTO and OTOCO** extend the spot order lists that F14/F15 built for OCO. Backtests support them through the candle matcher.
- **Futures TP and SL** extend the futures account (F25). The take-profit orders use the same trigger code as stops, with the opposite direction.
- No GTD on spot (Binance has none).

## Phase A: orders (backend)

- Spot OTO and OTOCO: live (book matcher), backtest (candle matcher), MCP `place_order_list` (or the existing OCO tool extended with `list_type`), REST, and the journal. Binance's refusal texts and the cancel rules above.
- Futures:
  - `TAKE_PROFIT` and `TAKE_PROFIT_MARKET`;
  - `closePosition`;
  - TP/SL attached to an order (placed on fill) or a position;
  - GTD with the 600 s rule;
  - -2021 for trailing.
  - Live, backtest, MCP and REST.

**Tests A1:** by hand:

- an OTO fills its working order, then its pending order fills;
- a partial fill places nothing;
- cancelling the working order cancels the list;
- an OTOCO's pending pair cancels as an OCO;
- the order count;
- the refusals.

**Tests A2:** by hand:

- TP and stop trigger directions for BUY and SELL on last and mark;
- `closePosition` closes the full position (one-way and hedge), and its refusal rules;
- an attached TP/SL is placed on fill, and the second is cancelled when the first fills;
- GTD expires at its time, and a GTD under 600 s is refused;
- trailing -2021;
- all of it in a backtest too.

## Phase B: algo orders and the Futures Grid (backend)

- TWAP and VP (spot and futures), live and in backtests, with the limits above (duration, notional, open counts, the `minQty` per minute), statuses, executed quantity and average price, sub-orders, cancel, and restart recovery (resumes on the next minute and keeps the executed quantity).
- `bot.futures_grid`, with the settings above, through the F21 bot service (validate, backtest, start live, stop with close or keep, bot numbers: grid profit, APR, runtime, liquidation price).

**Tests B1:** by hand:

- a TWAP of 0.5 BTC over 600 s fills 10 slices, and an unfilled slice carries over;
- the limit price stops slices;
- the end expires the rest;
- VP slices for each urgency from scripted trade volume;
- the notional, duration and count refusals;
- a restart mid-TWAP.

**Tests B2:** by hand:

- neutral, long and short futures grids open and trade as described;
- the stop prices end the bot;
- a liquidation stops the bot;
- a backtest equals a live run on the same scripted prices.

## Phase C: web

- The Spot order form gains OTO and OTOCO, with Binance's layout. The Futures order form gains TP/SL (attached), take-profit types, `closePosition` and GTD.
- On the Bots page:
  - TWAP and VP forms with their progress (executed and average price, sub-orders, cancel);
  - Futures Grid create, backtest and run, with its numbers;
  - en and es, keyboard use, and axe in both themes.

**Tests C1:** unit and e2e on the offline market:

- an OTOCO from the form;
- an attached TP/SL from the Futures form;
- a TWAP with its progress;
- a Futures Grid backtest, then a start;
- Spanish and axe.

## Progress

- Spec written (2026-12-10).
- A1 (spot OTO and OTOCO) built:
  - `domain/exchange/order_lists.py`;
  - `Account.place_list`, with the pending legs held as `PENDING_NEW` until the working order fully fills;
  - the cancel and expire cascade, and the `MAX_NUM_ORDERS` counts;
  - candle and book matchers, live recovery, strategy intents;
  - MCP `place_order_list` and REST `POST /api/orders/lists`.
  - Deviations:
    - the OTOCO sibling ends `EXPIRED`, as OCO does;
    - a pending quote quantity is refused for every pending type;
    - the pending quantity must fit the working fill after the fee (at the higher rate), or the pending legs expire at activation;
    - the symbol's `oto_allowed` flag is required (and `oco_allowed` for OTOCO).
  - Gates, by the lead, in 3 chunks (memory): 782 domain + 782 application + 510 other tests; ruff and pyright clean. The MCP tool count is now 31.
- A2 built:
  - futures `TAKE_PROFIT` and `TAKE_PROFIT_MARKET` (on last or mark);
  - `closePosition`, with Binance's refusals; it carries no `reduceOnly`;
  - TP/SL attached to an order (placed on fill; the sibling is cancelled), and position TP/SL (`set_position_tpsl`, MCP and REST);
  - futures GTD (the 600 s rule, milliseconds dropped, expiry live and in backtests, which is candle-granular); spot GTD is refused;
  - trailing -2021, and `callbackRate` 0.1 to 20.
  - Also the A1 gaps: an agent OTOCO with all 3 legs checked, and REST lists.
  - Gates: 815 domain, 792 application and 515 other tests; ruff and pyright clean; MCP tools 32.
  - Deviation under test: position TP/SL cancels every closing order on the leg.
- Phase A tester: 19 tests by hand (17 pass, 2 strict xfail). Checked:
  - OTO money through a partial and then a full fill (pending SELL = net 0.999), and an OTOCO cancelled after a partial fill;
  - attached TP/SL placed only on a full fill;
  - closing or flipping the position never opens a new one;
  - hedge legs keep their own stops;
  - the GTD 600 s boundary, and trailing -2021 at the exact activation;
  - live and backtest give the same attached TP (10,189.80).
  - The suspected deviation did not hold: position TP/SL cancels only `closePosition` orders, and a person's reduce-only limit survives.
  - Bugs:
    1. a GTD order whose time passed while the app was down still filled after the restart;
    2. TP and SL crossed in one futures backtest candle: the TP won by list order (decision: the stop wins, as for spot OCO without the magnifier);
    3. an older one: `use_bnb` never applied to a live, paper or backtest fill (no caller passed a BNB price).
  - A fix builder is working on all three.
- Fixes (phase A): a GTD order expires at recovery and before every book, trade, mark and tick event; attached TP and SL in one candle keep the stop without the magnifier, and with it the small candles decide.
- Fixes (phase A): `use_bnb` pays the BNB fee at the BNBUSDT price (ticker port for live and paper, stored BNBUSDT candles in backtests, else the received asset with a `bnb_unavailable` run notice).
- Gates: 830 domain, 809 application and 515 other tests (2 skipped); ruff and pyright clean.
- B1 built: TWAP and VP algo orders, spot and futures, live and in backtests (`domain/algo.py`, `domain/engine/algos.py`, `application/algo_orders.py`, `application/algo_venues.py`), the `algo_orders` table (migration 16), MCP `place_algo_order` and `cancel_algo_order`, REST routes, and restart recovery.
- B1 deviations: missed slices carry over; backtests are exact only on 1m candles; the spot VP open limit is 20. Gates: 861 domain, 812 application and 518 other tests (2 skipped); ruff and pyright clean; two stale test assertions fixed (schema version 16, pyright typing).

- B2 built: `bot.futures_grid` (`bots/futures_grid.py`, `futures_grid_numbers`) through the F21 service, MCP and REST. Neutral, long and short; each level takes investment / (N + 1) of margin, the reserved quote is the investment, leverage is set on the run's account, and a liquidation ends the run (backtest candle or live run).
- B2 tests: 35 backtest and numbers tests (hand values in comments), 2 live (equal to the backtest; liquidation stop), 4 REST. Gates: 861 domain, 849 application, 522 other (2 skipped); ruff and pyright clean.
- Phase B tester: 20 tests by hand (TWAP and VP boundaries, money, restart; grid modes, liquidation, stops), all pass, no product bugs. Not covered live: futures TWAP/VP, long-mode and stop-price grid runs, and a futures live restart.
- Phase C (web) next.

## Result

Finished 2026-12-10.

**How to test it:**

- Backend: `uv run pytest -q backend/tests/application -k "f26 or f21"` and `uv run pytest -q backend/tests`.
- Web: `cd web; npm run build; npx playwright test e2e/f26-orders.spec.ts`. The Bots page is at `/bots`; the order forms are on the Spot and Futures pages.
- Gates: `uv run ruff check .`, `uv run pyright`.

**How it was tested:**

- Phase A (orders), by hand: 19 tests, 17 passing and 2 strict xfail. Covers OTO and OTOCO money, cancel cascades, attached TP/SL on fill, GTD at the 600 s boundary, trailing -2021, and live versus backtest equality.
- Phase B (algo orders and Futures Grid), by hand: 20 tester tests, all passing. Covers TWAP and VP boundaries, money, restart, grid modes, liquidation and stops. Backtest equals live on scripted prices.
- Web: 6 F26 e2e tests on the offline market (OTOCO from the form, attached TP/SL, TWAP with progress, Futures Grid preview and backtest then create, Spanish with no English labels, keyboard tabs, axe in both themes).
- Reserved names: `bot.futures_grid` is refused for a person's save and accepted for the bot service and for the web backtest and start.
- Gates at close: ruff clean; pytest 871 application tests and 522 other tests (2 skipped); pyright 0 errors; full e2e 16 files in 4 batches, all passing (batch 4 failed once on `trading.spec.ts` "a market buy fills", passed alone and on rerun).

**Known limits:**

- TWAP and VP backtests are exact only on 1m candles.
- VP participation rates (5%, 10%, 20% of the last minute's volume) are our choice; Binance does not publish them.
- Missed TWAP slices carry over to the next slice.
- Spot VP open limit is 20.
- GTD in backtests is candle-granular.
- Futures TWAP and VP, long-mode and stop-price grid runs, and a futures live restart are not covered live (only in the tester and backtests).
- Binance rules were read through a summariser on 2026-12-10; re-check the values in the Binance UI.
