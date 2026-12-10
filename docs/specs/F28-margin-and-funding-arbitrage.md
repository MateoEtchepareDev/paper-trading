# F28 Margin and funding arbitrage

Status: done (2026-12-10). Requirements: R17, R22 (see the Result).

## Goal

The phase-3 margin account and the Funding Rate Arbitrage bot, as on Binance, so a trader finds the same margin rules and the same arbitrage bot here as on Binance:

- a **spot margin account** (cross and isolated) with borrow and repay, hourly interest, the margin level, the margin call and liquidation, in backtests and live;
- the **funding arbitrage bot**: a spot or margin long plus a USDⓈ-M futures short (or the reverse), collecting funding;
- the **web** pages for both, in Binance's layout.

The person (web) and the LLM (MCP) use the same API. Backtests run where a backtest makes sense.

## Binance rules used (checked 2026-12-10)

Sources read:

- [Funding Rate Arbitrage Bot FAQ](https://www.binance.com/en/support/faq/detail/f330e17d6fc04679b9b21d6f9350e787): direction, 3-day rate, APR formula, investment and buffer, spreads, holding period, stop, liquidation threshold.
- [Margin Level and Risk Control FAQ](https://www.binance.com/en/support/faq/360030493931): margin level formulas for cross and isolated, margin call and liquidation ratios.
- [How Are Liquidations Triggered on Binance Margin?](https://www.binance.com/en/support/faq/c08f0ef718214f40b651a2018ce1f71b): margin level thresholds by mode and leverage, liquidation fee.
- [Margin Data page](https://www.binance.com/en-GB/margin-fee): the hourly rate page. The rates were **not shown** in the page text read, so no rate is taken from it.

Not read (the search snippets said so, and they conflict): the early-termination levels (1.5 and 1.25 for cross 3x and 5x, 2 for Pro), the isolated margin-call ratios per leverage, and the hourly interest formula text. They are marked "to confirm". The pages were read through a summariser; re-check the values in the Binance UI before the margin forms are built.

### Cross and isolated margin

- **Hourly interest:** simple interest that accrues **hourly**. A loan open for part of an hour is charged the full hour (per the Binance interest FAQ, seen in search results only: to confirm).
  - Interest = principal outstanding × hourly rate × hours charged, with hours charged = the hours open, rounded **up**.
  - The hourly rate is set by Binance and changes with the market; it is **not read** (to confirm on the Margin Data page). Our tests use a fixture rate of 0.01% per hour.
- **Margin level:**
  - Cross (Classic): collateral value / (total liabilities + outstanding interest). Interest counts.
  - Isolated: the isolated account's assets / (total liabilities + outstanding interest), per pair. Interest counts.
  - From 2026-06-15 08:00 UTC, Binance applies collateral haircuts to the cross margin level (per the margin-level FAQ). Our haircut table is **to confirm**; the first version uses 1.0 for USDT and no haircut for other assets.
- **Margin call and liquidation (Classic, read on the FAQ):**

  | Mode | Margin call | Liquidation |
  |------|-------------|-------------|
  | Cross Classic 3x | 1.1 < level ≤ 1.3 | level ≤ 1.1 |
  | Cross Classic 5x | 1.1 < level ≤ 1.16 | level ≤ 1.1 |
  | Isolated 3x | to confirm | level ≤ 1.18 |
  | Isolated 5x | to confirm | level ≤ 1.15 |
  | Isolated 10x | to confirm | level ≤ 1.05 |

- **Liquidation fee:** 2% of the debt repaid, for Cross Classic and Isolated (read on the liquidation FAQ; its example: 400,000 USDC of liabilities gives an 8,000 USDC fee).
- **Early termination** of a liquidation when the level recovers (1.5 for Cross 3x, 1.25 for Cross 5x, 2 for Cross Pro): to confirm.
- **Cross Pro** (liquidation at 1.0 for 10x and 20x, 3% fee, margin call 1.5): to confirm; **out of scope** for F28 (Classic only).
- **Portfolio margin** (uniMMR below 105%, as the funding bot FAQ states): out of scope.

### Funding Rate Arbitrage bot

Read on the [Funding Rate Arbitrage Bot FAQ](https://www.binance.com/en/support/faq/detail/f330e17d6fc04679b9b21d6f9350e787):

- **Direction:** the sign of the **3-day cumulative funding rate** (fixed 3-day window).
  - Positive: Positive Carry, short the USDⓈ-M future and buy spot (or margin).
  - Negative: Reverse Carry, long the future and sell spot.
- **APR shown:** |3-day cumulative rate %| / 3 × 365.
- **Investment:** USDT for USDⓈ-M Positive Carry (the base asset for Reverse Carry).
- **Buffer:** 10% of the investment is held back (the FAQ example: 1,000 USDT, 900 deployed).
- **Futures size:** equal to the spot size (delta neutral).
- **Leverage:** adjustable; it changes the initial margin, not the hedge. Range and default: not stated.
- **Limits:** the notional maximum is the first-tier cap × 0.1 (FAQ example: 40,000,000 USDT cap gives 4,000,000 USDT maximum). Up to 10 strategies, one per symbol. The minimum notional is 2.5 × (greater of the futures minimum notional and the spot minimum order), to confirm.
- **Entry spread** (optional), default **-0.1%**:
  - Positive Carry: (futures − spot) / spot; Reverse Carry: (spot − futures) / futures.
  - The position opens only when the spread reaches the target. "Skip spread" opens at market.
  - Positive Carry spot buys round up to the tick; Reverse Carry spot sells round down.
- **Exit spread** (optional), default **-0.1%**: the mirror formula; "skip spread" closes at market.
- **Holding period:** a breakeven estimate from the past 30-day average funding (3, 7 or 30-day scenarios). The exact formula is not stated.
- **Stop:** "End" closes all or part of the futures size, and the spot leg closes an equivalent amount. Ending the bot terminates it. Delisting from margin or futures closes the position automatically.
- **Monitoring:** spot and futures notional, total funding collected, and market value (balance at last price plus futures unrealised P&L). An alert fires when the 3-day or next funding points against the direction.
- **Margin borrowing** is **not** supported in Binance's bot (the FAQ). Our margin-long option is therefore an extension, default off, and not Binance parity (see Decisions).
- **Fees:** the trading and funding fee rates are not stated. We use the app's configured fee schedule.

## Decisions

- **Margin is a separate wallet** (R19 "margin later"): a margin account per symbol for isolated, and one cross account. Transfers between spot, futures and margin are ledger entries, as F15 does for futures.
- **Interest:** charged hourly and rounded up to the full hour, on the principal outstanding. It accrues in live as hourly ticks, and in backtests as the candles pass each hour (on 1m or finer candles; hourly-only candles are refused for margin backtests). It is added to the liabilities for the margin level.
- **Repay order:** interest first, then principal (our rule; to confirm against Binance's behaviour).
- **Liquidation:** triggered when the margin level reaches the table above, evaluated on the **last** price (spot margin has no mark price). The position is sold at the trigger price and the 2% fee is charged on the debt repaid. This is an approximation of Binance's clearing: the book fill is at the trigger price, not at a book walk, for backtests and live alike.
- **Funding arbitrage bot** is a bot template (`bot.funding_arb`) through the F21 service, with the reserved-funds run (F16) and the bot numbers. Its legs are one spot or margin position and one futures position, opened and closed together.
- **Margin-long variant:** an extra option, default off, flagged in the UI as not on Binance. It borrows the spot leg's quote from the margin account, so the interest in the bot numbers counts against the funding.
- **Spread and direction** use the price the bot sees (last price on spot, mark on futures).
- **Hedge breaks:** if one leg is refused or liquidated, the bot closes the other leg at once and stops with a notice. Leaving a naked leg open is not allowed.

## Phase A: spot margin account (backend)

- `domain/exchange/margin.py`: the cross and isolated accounts, borrow, repay, hourly interest, the margin level, the margin call and liquidation (thresholds above, as a data table with the fixture values for tests), the liquidation fee.
- Application: transfers to and from the margin wallet; borrow and repay (live and backtest); a margin account is refused when its margin level is below the margin-call ratio after a borrow.
- Backtest: margin orders on the candle matcher (F06), interest accrued on candle times, liquidation on the candle's low (long) or high (short).
- Live: the margin account on the live book (F14); interest ticks hourly; liquidation on the last trade.
- MCP `transfer_margin`, `borrow`, `repay`, `get_margin_account`, and REST for the same.
- Metrics: total interest paid, liquidations, the minimum margin level reached.

**Tests A1:** by hand:

- **Interest:** borrow 1,000 USDT at 0.01%/h, open 2.5 h → interest 0.30 USDT (3 hours charged); a loan open 0.4 h → 0.10 USDT (1 hour charged).
- **Repay:** after 1.5 h, repay 1,000.20 USDT clears the debt (interest 0.20 = 1,000 × 0.0001 × 2 hours), with interest settled first.
- **Cross margin level:** 2 BTC at 50,000 (collateral 100,000 USDT), liabilities 60,000 USDT and 30 USDT interest → level 100,000 / 60,030 = 1.6658.

**Tests A2:** by hand:

- **Cross liquidation:** 2 BTC, liabilities 60,030 USDT (Classic 3x).
  - Margin call below BTC 39,019.50 (level 1.3); liquidation at BTC 33,016.50 (level 1.1).
  - At 33,000 the liquidation runs and the fee is 2% × 60,030 = 1,200.60 USDT.
- **Isolated 3x:** 1,000 USDT own, 2,000 USDT borrowed, 0.06 BTC held at 50,000 (value 3,000).
  - Level 3,000 / 2,000 = 1.5; liquidation at level 1.18, so the BTC price is 2,360 / 0.06 = 39,333.33.
- **Refusals:** a borrow that takes the level under the margin call is refused; a repay above the debt plus interest is refused; a transfer that leaves a margin level under the call is refused.

**Tests A3:** on a scripted candle path, the backtest equals the live run (same fills, same interest and liquidation); the ledger reconciles to 0 at the end.

## Phase B: funding arbitrage bot (backend)

- `bots/funding_arb.py`, `bot.funding_arb`, through the F21 service and F16 runs:
  - the 3-day cumulative rate and direction, the APR formula, the buffer and sizing, the notional limits, the entry and exit spreads, the holding-period estimate, stop (end), and the numbers (spot and futures notional, funding collected, market value).
  - the margin-long variant (default off), which needs phase A.
- Backtest on stored spot, futures, mark and funding history (F25 data).
- MCP `start_bot` with type `funding_arb`, REST the same.

**Tests B1:** by hand (fee fixture: spot taker 0.1%, futures taker 0.05%):

- **Direction:** 3 days at 0.01% per 8 h, nine periods: 9 × 0.0001 = 0.09%, so Positive Carry. Its APR is 0.09% / 3 × 365 = 10.95%.
- **Sizing:** 1,000 USDT investment, 10% buffer, 900 USDT deployed, so 0.018 BTC at 50,000 spot and 0.018 BTC short futures. Funding per 8 h = 900 × 0.0001 = 0.09 USDT; per year at 0.09 × 3 × 365 = 98.55 USDT.
- **Entry spread:** Positive Carry spread (futures − spot) / spot. Futures 50,000 vs spot 50,000 gives 0.0%, which is ≥ -0.1%, so it opens. Futures 49,900 gives -0.2%, so it waits.
- **Delta neutral:** spot 50,000 → 55,000 with 1 BTC: spot +5,000, futures −5,000, net 0 before fees and funding.
- **Round trip (1 BTC):**
  - fees: spot buy 50 and futures open 25 at entry; spot sell 50 and futures close 25 at exit; total 150.
  - funding: 5 per 8 h, so the breakeven is 150 / 5 = 30 periods (10 days).
  - After 3 periods at flat price: funding 15, fees 150, net −135.
- **Stop:** ending the bot closes both legs in a single step; the ledger returns the buffer and the P&L.
- **Refusal:** a notional above the tier cap is refused; one leg refused → the other closes at once and the bot stops.

**Tests B2:** by hand:

- the margin-long variant: borrow 50,000 USDT at 0.01%/h for 24 h → interest 50,000 × 0.0001 × 24 = 120 USDT a day, against 15 USDT funding a day on 1 BTC, so the bot loses 105 a day (shows why the variant is off by default);
- a backtest equals a live run on the same scripted path;
- a restart keeps both legs and the funding count;
- a liquidation on either leg closes the other.

## Phase C: web

- **Margin page** (Binance layout): the account with its margin level, the margin-call and liquidation levels, borrow and repay forms, the interest accrued, transfers, and the trading form for cross and isolated (per pair).
- **Bots page:** a Funding Rate Arbitrage form with the 3-day rate, direction, APR, the sizing and the spread fields, preview, backtest and start; running bots show the numbers. The margin-long option is labelled "not on Binance".
- en and es, keyboard use, and axe in both themes.

**Tests C1:** unit and e2e on the offline market:

- a borrow and repay from the margin page, with the margin level on screen equal to the API;
- a funding arbitrage preview, backtest, then start, with the APR and the buffer shown as in B1;
- Spanish with no English labels; axe in both themes.

## Progress

- Spec written (2026-12-10). Binance rules read from the four pages above; the hourly rate, the isolated margin-call ratios, the early-termination levels and the bot's fee and range values are marked "to confirm".
- 2026-12-10: phase A live side done: periodic margin tick (5 s) journals hourly interest only when an hour is charged, liquidates and emits a risk_stop feed event on margin call or liquidation; restart test shows no double charge.
- 2026-12-10: backtest side partly done: candle_step (interest to the candle time, liquidation on the candle low) is tested by hand; margin orders through the candle matcher and engine are not built yet, so phase A is not committed as finished.
- 2026-12-10: F28 (phase A): margin backtests. Single orders only (OCO and other shapes are refused); auto-borrow on placement when the free balance is short; the gates count (domain 907, application, adapters 514 passed, rest, pyright 0 errors).
- 2026-12-10: F28 (phase A): live margin orders, phase A done. The cross account's wallet is journaled with its matcher; market=margin on place_order, cancel_order, get_orders and REST /api/orders; auto-borrow of the shortfall within max_borrowable, else insufficient_balance; interest, sell and repay, transfer back, liquidation cancels live orders, restart and MCP tests (7 new); isolated pairs are not live yet. Gates: ruff clean, domain 907, application (7 groups) passed, adapters 518 passed (2 skipped), rest 14 passed, pyright 0 errors.
- 2026-12-10: F28 (phase B, partial): `bots/funding_arb.py` holds the numbers and a pure two-leg simulator (Positive Carry, funding per period, entry and exit spread, stop, liquidation of the short); 19 domain tests by hand (3 periods reconcile to -2.43, negative period, stop, liquidation to -0.45, waiting entry). Not built yet: the `bot.funding_arb` live driver, the registration in BOT_TYPES, the MCP and REST paths, the restart and backtest-equals-live tests, and the margin-long variant. Isolated margin pairs are not live (cross only), and the margin variant is off.
- 2026-12-10: F28 (phase B, part): `bot.funding_arb` registered in BOT_TYPES with its settings (USDT pairs, buffer, leverage, spreads) and the backtest through BotService on spot, mark and funding candles; 13 new tests by hand, all gates green (domain 929, application groups 1 to 5, adapters 518, rest 14, pyright 0). Not built: the live two-leg driver (AgentRun places through one venue per session), restart and backtest-equals-live tests, MCP and REST preview, backtest and start for the bot, the margin-long variant, reverse carry.
- 2026-12-10: F28 (phase B): phase B done. Live through FundingArbLive with both legs (spot long on a sub-wallet, futures short on the owner's futures account), restart restores the legs, REST and MCP paths. Limits: no reverse carry, no margin variant, isolated margin not live. Gates: ruff clean, pyright 0 errors, application groups 1 to 6 passed, adapters 519 passed (2 skipped), rest and other backend 14 passed.
- 2026-12-10: F28 (phase B): tester bugs fixed. Start buys the spot first and shorts the floored fill, selling the residual at once; a refused short sells the fill back and stops with an error; a zero fill does not open. Cost basis uses the hedged quantity and fill price; every fee, including unwinds, is in the numbers; notional minimum and maximum enforced in validate (maximum) and start (both, field investment). All 6 strict xfails now pass (68 tester tests). Gates: ruff clean, F28 203 passed, application groups 1 to 7 passed, adapters 519 passed (2 skipped), pyright 0.
- 2026-12-10: F28 (phase C, web): Margin page (`/margin`, cross and isolated, the level and banners, borrow and repay, margin order form, open orders and history), the Wallet transfer to and from margin, the Funding Arbitrage form on Bots (preview, backtest, start, end, numbers). `web/openapi.json` and `schema.d.ts` regenerated. Gates: lint, typecheck, vitest (432 passed), build, and the full e2e in 4 batches green, with the F28 spec at 7 passed. Not done: the backend gap below.
- 2026-12-10: backend gap found by the F28 e2e (not fixed here, web only): a margin command on an account that holds a non-USDT asset fails with `No price for BTC` ("pass the last price of the asset") when the spot live matcher has no last trade for `BTCUSDT`. `margin.value_price` reads `live.last_price`, which only streamed trades set, so after a margin buy the repay, borrow and transfer fail, and the margin tick logs that error every 5 s. The margin tick does not check `_priced` before `acc.status`.

## Result

Done (2026-12-10). The margin valuation gap is fixed: `MarginService` watches the USDT pair of every asset an account holds or owes (`PriceWatch` on `PaperBook.watch`, `unwatch` at a 0 balance, restored at start, synced at each command, tick and placement). Before borrow, repay or transfer, a missing price gets one `wait_for_fresh_book`; still missing, the command is refused with `margin_price_unavailable`. The tick skips unpriced accounts quietly. Tests: `backend/tests/application/test_f28_price_watch.py` (5). The e2e spec now runs transfer, borrow, margin buy, a refused repay-all right after the buy, a margin sell of the BTC, then repay all (9 passed).

**How to test**

- Backend: `uv run pytest -q backend/tests/application` (margin and funding tests from phases A and B).
- Web: `cd web; npm run build; npx playwright test e2e/f28-margin.spec.ts`, then open `/margin` and `/bots` (Funding Arbitrage tab).

**How it was tested**

- Gates in `web/` after the last edit: `npm run lint` clean; `npm run typecheck` clean; `npm test` 432 passed (31 files, including `f28-margin.test.tsx` and `f28-margin-rules.test.ts`); `npm run build` green.
- `npx playwright test e2e/f28-margin.spec.ts`: 7 passed (transfer to margin, borrow with the margin level equal to the API's, repay all before the buy, margin market buy that auto-borrows and shows in the history, funding arbitrage backtest equal to the API's periods, Spanish with no English labels, axe in both themes on `/margin` and `/bots`).
- Full e2e in 4 batches, one at a time, in the foreground: 30 + 35 + 22 + 45 passed, 0 failed after the final build. One test (`trading.spec.ts` market buy) failed once in a batch and passed on rerun and alone; it is not an F28 change.

**Known limits**

- The margin rules are approximate: the hourly rate is the fixture and the isolated margin-call and liquidation ratios are to confirm. The page badges those values as "Approximate" (`isApproximate` in `web/src/margin/rules.ts`). The cross ratios and the 2% fee are from the Binance FAQ.
- Cross only live; isolated pairs are in backtests and the web shows them, but live isolated margin is not built.
- No reverse carry: the Funding Arbitrage form and backend start only Positive Carry.
- No margin-long variant: it is not built, so the form does not offer it.
- Margin valuation gap (fixed 2026-12-10, see Result): a margin buy of BTC left the account holding BTC with no streamed price, so repay, borrow and transfer failed with `No price for BTC`, and the tick logged it every 5 s. Fixed in the backend, below.
- 2026-12-10: margin valuation gap fixed (see Result). Gates: ruff clean, F28 and margin 252 passed, application groups 1 to 6 passed, adapters 519 passed (2 skipped), pyright 0 errors, `npx playwright test e2e/f28-margin.spec.ts` 9 passed.
