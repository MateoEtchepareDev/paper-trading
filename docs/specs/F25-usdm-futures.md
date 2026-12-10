# F25 USDⓈ-M futures

Status: done. Requirements: R17, R21 ([exchange-parity.md](../exchange-parity.md) "Rules copied from Binance", "Data needed"; [design.md](../design.md) U21). Depends on F04 (exchange model), F06 (candle matcher), F10, F13 to F16 (live), F19 and F20 (web).

## Goal

USDⓈ-M perpetuals as on Binance: leverage per symbol, cross or isolated margin, one-way or hedge mode, reduce-only, mark price, funding at the real historical rates, and liquidation at mark price. They work in backtests and live, for the person and the LLM, with a Futures page in Binance's layout. TP/SL attached to orders and take-profit order types are F26.

This is the largest feature, so it is built in three phases, each with its own builder, tester and gates: **A** the domain and backtests, **B** live, **C** the web.

## Binance rules used (checked 2026-12-08)

Sources: [Leverage and Margin of USDⓈ-M Futures](https://www.binance.com/en/support/faq/360033162192), [How to Calculate Liquidation Price of USDⓈ-M Contracts](https://www.binance.com/en/support/faq/how-to-calculate-liquidation-price-of-usd%E2%93%A2-m-contracts-b3c689c1f50a44cabb3a84e663b81d93), [Notional and Leverage Brackets (USER_DATA)](https://developers.binance.com/docs/derivatives/usds-margined-futures/account/rest-api/Notional-and-Leverage-Brackets).

- **Maintenance margin** = position notional × MMR − maintenance amount (cum), with the MMR and cum of the bracket the notional falls in; notional = mark price × size.
- **Initial margin** = notional / leverage. The leverage is capped by the bracket's max leverage for the position's notional.
- **Liquidation price.** The variables are Binance's (the formula on its FAQ is an image; this is its standard text form):

  `LP = (WB − TMM1 + UPNL1 + cumB + cumL + cumS − Side1BOTH·Position1BOTH·EP1BOTH − Position1LONG·EP1LONG + Position1SHORT·EP1SHORT) / (Position1BOTH·MMR_B + Position1LONG·MMR_L + Position1SHORT·MMR_S − Side1BOTH·Position1BOTH − Position1LONG + Position1SHORT)`

  - WB is the cross wallet balance, or the isolated wallet balance of that position.
  - TMM1 and UPNL1 are the other contracts' maintenance margin and unrealised P&L (both 0 when isolated).
  - When LP's notional falls in another bracket, recompute with that bracket.
  - The tests check the formula independently: at LP, the margin balance equals the maintenance margin.
- **Liquidation** is triggered by the **mark price**. The position is closed at the liquidation price.
  - Approximation (documented): Binance charges a clearance fee and sends the rest to its insurance fund. Here the remaining maintenance margin of an isolated position is charged as a clearance fee, so its margin ends at 0. For cross, the positions are closed and the cross wallet keeps what remains.
- **Brackets:** Binance's bracket endpoint is USER_DATA (it needs an API key), and the app uses public data only. So the brackets are a **data file**, `data_dir/futures_brackets.json` (per symbol: the notional floor and cap, max leverage, MMR and cum).
  - The app ships approximate defaults for BTCUSDT and ETHUSDT, plus a generic table for other symbols, labelled "approximate: check Binance's Leverage & Margin page".
  - The person can edit them in Settings, and the run's data fingerprint records the bracket version used.
- **Funding:**
  - At each funding time (every 8 h, or the symbol's interval), funding = position notional at mark × the funding rate. Longs pay when the rate is positive; shorts receive.
  - The historical rates are public (`/fapi/v1/fundingRate`), and so are the mark price candles (`/fapi/v1/markPriceKlines`), downloaded and stored like candles.
- **Modes:**
  - one-way (`BOTH`) or hedge (`LONG` and `SHORT` legs), per account;
  - cross or isolated, per symbol;
  - leverage 1 to the bracket max, per symbol.
  - Mode changes are refused while positions or open orders exist on that symbol, as on Binance.
- **Orders:** market, limit, post only, stop-limit, stop-market and trailing (F06 and F14 rules), with **reduce-only** (it may only shrink a position, and is cancelled when the position is gone) and the trigger type **last or mark price**.
- **Wallets:** a separate futures USDT wallet, with transfers between spot and futures (F15/U wallet). Margin is locked from it.

## Phase A: domain and backtests

- `domain/exchange/futures.py`:
  - positions per symbol and side;
  - margin by mode;
  - brackets, initial and maintenance margin, the liquidation price, funding and reduce-only;
  - all in `Decimal`, as pure functions plus a `FuturesAccount` beside the spot `Account`.
- The backtest takes `market: "spot" | "futures"`, plus leverage, margin mode, position mode and `trigger_price_type`.
  - Data: trade candles, mark price candles and funding history for the period (gaps reported).
  - The engine applies funding at funding times and checks liquidation on the mark candle's high or low; the worse side is used.
- SDK: the strategy can open shorts, read its position (side, size, entry, unrealised P&L, liquidation price, margin ratio) and set `reduce_only`.
  - Spot strategies are unchanged.
- Metrics: total funding paid and received, liquidations, and max leverage used.
  - The guard counts futures runs as attempts like spot runs.
- MCP `set_futures_mode` and `get_positions`, plus `run_backtest(market="futures", ...)`; REST the same.

**Phase A acceptance criteria:**

- **A1:**
  - Initial and maintenance margin, cum and the liquidation price equal hand values for long and short, isolated and cross, one-way and hedge, on a 3-bracket test table, including a recompute when the liquidation price falls in another bracket.
  - The independent check: at LP, the margin balance equals the maintenance margin.
- **A2:**
  - Funding at hand-set rates: a long pays and a short receives, at the right times, on notional at mark.
  - A run's funding total is computed by hand.
- **A3:** A scripted backtest where the mark price drops through the liquidation price of a 20x isolated long.
  - The position is closed at the liquidation price, the clearance fee is charged, and the margin ends at 0.
  - The same with cross: the cross wallet absorbs the loss.
- **A4:** Reduce-only can't flip or grow a position; it is cancelled when the position closes. Mode changes are refused with open positions or orders.
- **A5:** Brackets cap leverage (125x refused above the first bracket's notional). Edited brackets change the results and the fingerprint.
- **A6:** Spot backtests are unchanged (the existing suite is green); a futures backtest is an attempt.

## Phase B: live

- Public live mark price and funding streams through CCXT (the `markPrice` stream). Liquidation is checked on every mark update. Funding is charged at funding time, and a missed funding time is charged on recovery.
- Live futures orders fill on the futures order book as F14 does for spot, with locked margin, reduce-only and mark or last triggers.
- Live runs, bots (Futures Grid is F26) and agent sessions may use futures. Agent hard limits gain max leverage and a max liquidation distance.
- Restart recovery keeps positions, margin, modes and pending funding.
- Events: `liquidation`, `funding`, and `margin_call` (margin ratio ≥ 80%), wired into F17 alerts.

**Phase B acceptance criteria:**

- **B1:** On the fake live market:
  - an open, partial close and close with fees and P&L by hand;
  - a liquidation from a mark price move;
  - funding at the funding time;
  - all ledgers reconcile.
- **B2:** Recovery after a restart mid-position and across a funding time.
- **B3:** An agent session on futures respects max leverage and refuses orders past its liquidation-distance limit.

## Phase C: web

- A **Futures** page in Binance's layout:
  - the chart with last and mark prices;
  - the order book;
  - an order form with leverage, margin mode and position mode controls, reduce-only and the trigger type;
  - positions (size, entry, mark, liquidation price, margin ratio and unrealised P&L), open orders, history, funding and transactions;
  - spot to futures transfers in Wallet;
  - brackets in Settings.
- en and es strings; axe; keyboard use.

**Phase C acceptance criteria:**

- **C1:**
  - Open a leveraged position from the form.
  - The position row equals the API, and the liquidation price line shows on the chart.
  - A mode change with an open position shows Binance's refusal.
- **C2:** Transfers between spot and futures; the brackets editor; axe 0 violations in both themes; no English in Spanish.

## Progress

- 2026-12-08: spec written. Binance's bracket endpoint is USER_DATA, so the brackets are a data file with approximate defaults. The FAQ's formula is an image; the standard text form is written above and is checked independently in the tests.

- Phase A1 (pure domain) done:
  - `domain/exchange/{brackets,futures,futures_errors}.py`, with a validated bracket table (cum_i = cum_{i−1} + floor_i × (mmr_i − mmr_{i−1})) and approximate defaults marked `approximate`;
  - positions use a signed size (Binance `positionAmt` style);
  - margins, the liquidation price (one-way and hedge, cross and isolated, with the bracket recompute), the settlement, funding, reduce-only and mode changes.
  - Tests: margins and liquidation prices on a 3-bracket table, every one checked independently (the margin balance equals the maintenance margin at the liquidation price); funding over a run (−20.6); 13 invalid-table cases.
  - 2,062 tests pass.
  - Lead re-checked an isolated long: (4000 − 40000) / (0.005 − 1) = 36,180.90, and at that price the margin balance 180.90 equals the maintenance margin 180.90.
  - Decisions (lead-confirmed, as on Binance):
    - a position-mode change is refused account-wide while any position or order exists, and a margin-mode change per symbol;
    - a reduce-only quantity above the position is capped (it never flips);
    - a liquidation price at or below 0 is clamped to 0.
  - `FuturesAccount` moves to A2.
- Phase A2 (futures backtests) built:
  - `futures_account.py`;
  - the engine applies funding and checks liquidation on the mark candle;
  - mark candles and funding history through the market-data port;
  - the brackets file, with a digest in the fingerprint;
  - the futures fields of `BacktestRequest`, in the attempt identity;
  - SDK shorts, `reduce_only` and `ctx.position`;
  - MCP `get_positions`, plus REST `/futures/settings/{symbol}` and `/runs/{id}/positions`.
  - Tests:
    - an isolated 20x long liquidated at the liquidation price (47,690.76, fee 19.08), and cross keeping 18.90;
    - funding paid and received (0.50);
    - edited brackets change the liquidation price and the fingerprint.
  - Bugs fixed while testing: every symbol used the generic bracket table; a wrong field name in the liquidation code.
  - Lead: the MCP tool is **`set_futures_mode`** (not `set_futures_settings`). The security guard forbids MCP tool names containing "setting", which keeps the person-only settings away from the LLM. Leverage and margin mode are trading choices, so the guard stays and the tool was renamed (design.md updated).
- Phase A tester: 41 tests, by hand.
  - It re-derived the builder's liquidation numbers independently and agrees: isolated LP = 4,750 / 0.0996 = 47,690.76; cross 47,238.96.
  - Also covered:
    - hedge legs, each with its own LP and funding, and mode-change refusals;
    - reduce-only (partial, oversize capped with no flip, cancelled when the position closes first);
    - a one-way flip;
    - funding timing, a negative rate, and notional at mark rather than last;
    - liquidation on the mark low only, and a gap through LP;
    - the bracket leverage cap, and the mark and last triggers;
    - REST at the HTTP level, and MCP through the protocol.
  - 1 bug: the hedge-mode funding metrics netted the legs (a long paying 0.50 and a short receiving 0.25 showed as 0.25 paid and 0 received).
    - Lead fix: `apply_funding_by_leg`, and the engine totals each leg's flow.
- Phase A gates: 2,112 backend tests; ruff and pyright clean.
- Not verified against Binance: in hedge cross mode, the whole account is liquidated when the net side reaches LP; an over-close of a hedge leg. Left as known limits.
- Phase B part 1 built:
  - `application/futures_live.py` (`LiveFutures`: one account per owner, rebuilt by replaying its command journal, migration 15);
  - `funding_clock.py`, and the `ccxt_mark.py` mark-price stream;
  - events `liquidation` (critical), `funding` and `margin_call` (warning).
  - Tests:
    - open, partial close and close by hand (970.02);
    - a 20x isolated liquidation at 47,690.76 (the same as phase A), with a margin call at ratio 0.954;
    - funding at 08:00 (5.00) and 16:00 (10.20);
    - ledgers reconcile;
    - a restart keeps everything, and funding missed while down is charged once.
  - 2,122 tests pass.
  - Funding uses the rate and mark from the last update before the funding time.
- Phase B part 2 built:
  - `futures_matching.py` (book fills through `BookMatcher`, with MARK-triggered stops);
  - futures-wallet reserves and returns;
  - the B3 limits policy (`max_leverage`, `max_liquidation_distance_pct`);
  - start and recover in the lifespan, run once;
  - MCP futures orders.
  - 2,136 tests pass. The hand numbers include a 3-level market walk (notional 25,006, fees 25.006) and a liquidation distance refused at 9.64% against 19.68%.
  - Found a bug that predates F25: two MCP tools were named `get_positions`, so the spot paper one was never exposed.
- Phase B part 3 built:
  - REST futures orders and positions, and `PUT /api/futures/live/{symbol}`;
  - the live MARK trigger per symbol;
  - **one MCP `get_positions`** (`run_id`, or `market` + `symbol`), fixing the shadowed spot tool;
  - trailing peaks journaled and restored after a restart;
  - `application/futures_requests.py`, shared by MCP and REST.
  - 2,144 tests pass.
- Phase B part 4 built:
  - agent sessions with `market="futures"`: funded from the futures wallet, orders routed to `FuturesLive`, the B3 facts (resulting leverage, liquidation distance) checked through `check_order`, and positions in the briefing;
  - live runs on futures (shorts, `reduce_only`, `ctx.position`).
  - 2,151 tests pass, checked from the repo root.
  - Deviations:
    - futures sessions skip the spot notional caps, which leverage and liquidation distance replace;
    - OCO is refused on futures;
    - in hedge mode, only the opened leg is previewed;
    - a stop with `close=false` keeps the margin with the owner.
  - Gaps the tester is probing:
    - own futures fills don't wake a session;
    - live futures runs use the candle close as the mark;
    - MCP and REST can't start a futures session or run.
- Phase B tester: 15 tests, by hand.
  - Checked:
    - money across manual trading, a run and transfers (9,900 = 10,000 − 100 + 200);
    - an isolated liquidation on one symbol leaves a cross position on another untouched, and margin call and liquidation fire once each;
    - hedge funding at two times (net −2.5, then −5.2), charged once across a restart;
    - B3 boundaries (both inclusive), and reduce orders are never refused;
    - a restart mid-everything: no double liquidation or funding.
  - **Bug:** cross liquidation and the cross margin ratio ignored other symbols' cross legs.
    - Example: 10,000 USDT with BTC long 1 at 50,000 and ETH long 10 at 2,000, both cross 10x. Binance's form gives (10,000 − 80 − 50,000) / (0.004 − 1) = **40,240.96**; the app gave 40,160.64 and did not liquidate at 40,200. The lead re-checked this by hand.
  - Gaps confirmed:
    - own futures fills don't wake a session;
    - MCP and REST can't start futures;
    - the run view shows the candle close as its mark (liquidation itself uses the real mark);
    - the person could not close an agent's leftover positions after `stop(close=false)`.
  - All five fixed:
    - **cross liquidation** uses WB = the cross wallet without isolated margin, and TMM1 and UPNL1 of the other cross legs at their own marks (the account keeps a mark per symbol); the repro gives 40,240.96. The cross margin ratio is the total cross maintenance margin / (the cross balance + all cross UPNL);
    - own futures fills wake the session and are stored;
    - MCP and REST start sessions and runs with `market`;
    - the run view uses the latest mark;
    - an admin-only `POST /api/agents/{id}/futures/close` closes an agent's leftover positions and releases the funds (not in MCP).
  - The backtest engine is single-symbol, so its cross terms are unchanged.
- Phase B gates: 2,169 backend tests (182 for F25); ruff and pyright clean.
- Phase C (web):
  - Built: the Futures page (chart with liquidation and mark lines, order book, order form, leverage capped at the bracket max, mode controls with Binance's refusal text, positions, orders, history, funding and transactions), an account panel, the mark, funding rate and countdown, transfers on Wallet, and the brackets editor in Settings.
  - Backend gaps it found, fixed:
    - routes `GET /api/futures/{live/{symbol},account,mark/{symbol},funding,brackets}` and `PUT /api/futures/brackets/{symbol}`;
    - the futures book on `GET /api/markets/{symbol}?market=futures`;
    - manual orders fund from the futures wallet, and transfers back take only free cash.
  - Found by the lead in the e2e:
    - **a futures market order after the stream had been released did not wait** (an old last price skipped the wait). Now the symbol is always watched for the call, and a book received after the call started is awaited (`wait_for_fresh_book`, by local receipt time, not the exchange's clock);
    - positions were hidden until the first mark (they now fall back to the last price, then the entry price);
    - the offline app had no mark stream (`LiveFakeMarkStream`).
  - Gates: 2,184 backend tests; web 332 unit tests; `f25-futures.spec.ts` 5 of 5; 260.28 KB gzipped JS.
- Phase C tester: 18 unit and 18 e2e tests (`f25-tester`). The page numbers match `GET /api/positions?market=futures` and `GET /api/futures/account` (hand values in the tests). It also checked hedge, isolated, reduce-only, the leverage cap, keyboard use, axe in both themes, and admin versus non-admin brackets. Bugs found:
  1. every futures post-only order was refused (LIMIT_MAKER was given a time in force);
  2. the form's Available read the futures wallet (0 after a manual order);
  3. a one-way short (side BOTH, negative size) was labelled Long;
  4. no es hints for futures errors;
  5. the post-only refusal used the web's own text, not Binance's;
  6. a blank required field disabled Buy with no message.
  - Noted: a saved bracket table changes `bracket_max_leverage` only after a restart (as documented).
  - Not reachable offline: a real funding charge on the page (the empty state and row rendering were tested).
  - All six fixed:
    - post-only has no time in force, as on spot;
    - Available reads `GET /api/futures/account`;
    - side from the size sign for BOTH;
    - es and en hints for every futures error code;
    - the backend's Binance text on refusals;
    - missing fields named at once.
- Full e2e at the close: 5 spot regressions from phase C, fixed by the lead.
  - The transfer form had overwritten the `wallet.balances` key (the Balances table caption), so the table lost its name and showed `{{asset}}`. The key was restored, and the form got `wallet.transferBalances`.
  - The wallet top-up test's Amount selector was scoped, because Wallet now has two Amount fields.

## Result

**Finished:** 2026-12-09.

**How to test it:**

```
uv run pytest -q backend/tests -k f25
cd web; npx vitest run tests/f25-futures.test.tsx tests/f25-tester.test.tsx; npm run build; npx playwright test e2e/f25-futures.spec.ts e2e/f25-tester.spec.ts
```

**Manual check** (offline: `PT_FAKE_MARKET=1 uv run python -m papertrading`):

1. Move 2,000 USDT from spot to futures on Wallet.
2. Open Futures, set 20x, and buy 0.01 BTCUSDT at market. The position row shows the entry, mark, liquidation price and margin ratio, and the chart draws the liquidation and mark lines.
3. Try to change the margin mode: Binance's refusal shows.
4. Close the position from the table, then move the free cash back to spot.
5. In Settings, edit a bracket as the admin. A bad tier is refused on its row and field.

In a backtest, `market="futures"` with leverage, mode and funding works through MCP `run_backtest` and the form.

**How it was tested:**

- Hand-computed numbers everywhere:
  - fees and P&L;
  - isolated and cross liquidation prices with Binance's formula (47,690.76 isolated 20x; 40,240.96 cross with a second symbol's leg);
  - funding at 8-hour times, with each hedge leg paying or receiving on its own;
  - margin ratio, and reconciled ledgers.
- Restarts:
  - positions, orders, trailing peaks and triggers recover from the journal;
  - funding missed while down is charged once;
  - no double liquidation.
- Agent hard limits at their exact boundaries; reduce orders are never refused.
- The web numbers equal the API. Also checked: hedge, isolated, keyboard only, Spanish, axe in both themes, and admin-only brackets.
- One builder and one independent tester per phase. All tester bugs fixed: the hedge funding metrics, cross liquidation across symbols, session wake-ups, post-only, one-way short labels, and more (see Progress).
- Gates: 2,185 backend tests; ruff and pyright clean. Web: 351 unit tests; full e2e at the close: 115 of 115, run alone in 3 batches (memory).

**Known limits:**

- Brackets are approximate defaults in `data_dir/futures_brackets.json`, editable in Settings. Binance's real tables need a signed endpoint. A saved table applies to running futures only after a restart.
- In the backtest engine, each run has one symbol, so cross terms from other symbols don't apply there.
- In hedge mode with cross margin, the combined account is liquidated, and over-closing a hedge leg is not checked against Binance.
- The offline market's funding rate is fixed at 0.01%. A real funding charge on the page was not reachable in the offline e2e.
- OCO is refused on futures. Futures Grid, OTO and OTOCO come with F26.

