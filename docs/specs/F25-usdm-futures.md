# F25 USDⓈ-M futures

Status: in progress (phase B). Requirements: R17, R21 ([exchange-parity.md](../exchange-parity.md) "Rules copied from Binance", "Data needed"; [design.md](../design.md) U21). Depends on F04 (exchange model), F06 (candle matcher), F10, F13 to F16 (live), F19 and F20 (web).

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
- Phase B (live) next.

## Result

_Not finished._
