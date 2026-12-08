# F21 Bots: Spot Grid, Spot DCA, Rebalancing

Status: **done** (2026-12-08). Requirements: R2, R22 ([exchange-parity.md](../exchange-parity.md) "Trading bots"). Depends on F09, F10, F16 and F19.

## Goal

The three Binance spot bots, with Binance's settings, so that a trader who practises here finds the same knobs on Binance. Each bot can be backtested before it starts, runs live as a reserved-funds run like any strategy (F16), and shows the bot numbers Binance shows (grid profit, APR, runtime). The LLM and the person use the same bots through MCP and REST.

## Binance settings (checked 2026-12-08)

Sources: [Spot Grid parameters](https://www.binance.com/en/support/faq/detail/688ff6ff08734848915de76a07b953dd), [Spot DCA parameters](https://www.binance.com/en-JP/support/faq/detail/797f6e465186474fac2add2f7ce0474a), [Rebalancing bot](https://www.binance.com/en/support/faq/29bbbd2e7fc24085be7a8a7d02779457). The page text was read through a summariser; check the values against the Binance UI when the web form is built.

- **Spot Grid:**
  - investment (quote), lower and upper price, number of grids (2 to 150), mode `arithmetic` (equal price step) or `geometric` (equal ratio);
  - optional trigger price, stop-loss price and take-profit price;
  - "sell base on stop".
  - Behaviour: at start, buy enough base at market for the grid levels above the price. Place a limit sell on each level above and a limit buy on each level below. When a buy fills, place a sell one level up; when a sell fills, place a buy one level down. Outside the range, orders rest and nothing new is placed.
  - Profit per grid is shown at creation (gross and after fees).
- **Spot DCA:**
  - base order and DCA order (quote, fees included);
  - price deviation 0.1 to 15%, max DCA orders per round;
  - price deviation multiplier and DCA order size multiplier (default 1, applied from the second DCA);
  - take profit % from the average entry: `fixed`, or `trailing` with a trailing %;
  - optional stop-loss % (ends the round and stops the bot), trigger price, and lower/upper price range (outside it only the base order executes);
  - cooldown between rounds (default 60 s).
  - A round: the base order, DCA buys at each deviation step, then take profit or stop-loss; next round after the cooldown.
- **Rebalancing:**
  - 2 to 10 coins with target allocation % (sum 100), investment in quote;
  - trigger by ratio threshold (0.5, 1, 2, 5, 10, 20, 30 or 50%), or by time interval (30m, 1h, 4h, 8h, 12h, 1d, 3d, 7d, 14d or 28d; at each interval it rebalances when the threshold is exceeded);
  - optional stop-loss and take-profit on portfolio value;
  - "sell all coins on stop" (off: coins go back to spot);
  - orders are limit IOC at the market price.
  - Each coin trades against the quote currency (for example BTCUSDT, ETHUSDT); multi-symbol runs are new here.

## Decisions

- Bots are **built-in strategy templates** in `backend/src/papertrading/bots/{grid,dca,rebalance}.py`, written against the F09 strategy SDK and run in the sandbox like any strategy, so backtest, live, recovery, risk stops, events and the journal all come for free.
  - Each bot's parameters are declared with Binance's names, ranges and defaults, and checked before start with field errors and hints.
  - Bot versions are saved like strategies under the reserved names `bot.grid`, `bot.dca` and `bot.rebalance`. Only the app writes them; the LLM cannot overwrite them.
- **Rebalancing runs as an agent session with a deterministic driver** (lead decision, 2026-12-08, replacing "multi-symbol runs"):
  - Agent sessions (F31) already have several symbols with one quote, a sub-wallet, prices, hard limits, a journal, recovery and the web pages.
  - A third driver `bot.rebalance` calls no model. On each wake (the session's timeframe), it compares the current allocation with the targets and places IOC limits at the market, within lot size. Each wake is journaled as a decision with its reason, such as "BTC 41.2% > 40% + 2%".
  - The time trigger is the session timeframe (30m to 1d; 3d to 28d become a wake counter). The ratio trigger is checked on every wake.
  - Its backtest is a small multi-symbol simulator in `bots/rebalance.py`: candles aligned by time, with the same Account, fees and lot rules as the engine, counted as an attempt.
  - Generic multi-symbol strategies in the sandbox stay out of scope (a later feature if needed).
- **Limit orders in live runs:** the grid needs resting limits filled by the F14 book matcher. Backtests use the candle matcher rules (F06). Check that the SDK can place, cancel and see fills of limit orders in both modes; extend it if not.
- **Bot numbers** on the run, per Binance:
  - grid: grid profit (sum of completed buy-sell pairs), floating P&L, total P&L, APR (annualised on the runtime), runtime, matched trades;
  - DCA: rounds completed, average entry, current round's DCA count, P&L;
  - rebalancing: current against target allocation, rebalances done, P&L against buy-and-hold of the initial allocation.
- **Surfaces:**
  - MCP: `list_bots` (types, parameters, ranges, defaults), `preview_bot` (type and params: grid levels, profit per grid, the funds needed, warnings), `backtest_bot` (through the F10 use case, counted as an attempt), `start_bot`, plus the existing `get_live` and `stop_live`.
  - REST: the same under `/api/bots`.
  - Web: a **Bots** page with the three bot forms (Binance layout: parameters, a preview of the levels on the chart, Backtest, Create), and running bots with their bot numbers, opening the F20 live page.
- **Agents:** a supervisor (F33) may list bot versions in its allowed strategies like any saved version; qualification is unchanged.

## Files

```
backend/src/papertrading/bots/{__init__,grid,dca,rebalance,params}.py
backend/src/papertrading/application/bots.py
backend/src/papertrading/application/agent_run.py, domain/agent/session.py              # the bot.rebalance driver
backend/src/papertrading/adapters/inbound/{mcp/bot_tools.py, rest/routes/bots.py}
backend/src/papertrading/guide/strategy_guide.md                                    # Bots section
web/src/pages/BotsPage.tsx, web/src/components/bots/*, i18n, routes
backend/tests/... test_f21_* ; web/tests/*, web/e2e/f21-*.spec.ts
```

## Tasks

1. Builder A (backend): bots, multi-symbol runs, bot numbers, MCP and REST.
2. Builder B (web): the Bots page (after A).
3. Tester: hand-checked bot behaviour, money, multi-symbol recovery, and the web.

## Acceptance criteria

- **AC1** Parameters:
  - every Binance range and default is enforced, with field errors and hints (grids 1 and 151, deviation 0.09 and 15.1, allocations summing to 99, 11 coins, a threshold of 3%);
  - `preview_bot` levels equal hand arithmetic for arithmetic and geometric grids.
- **AC2** Grid on a scripted price path, in a backtest and live on the fake book:
  - the order ladder, refills one level up and down, and the grid profit per completed pair equal hand arithmetic with fees;
  - outside the range nothing new is placed;
  - stop-loss and take-profit stop the bot.
- **AC3** DCA on a scripted dip-and-recover path:
  - the DCA trigger prices with the multipliers, the order sizes, the average entry, fixed and trailing take profit, the stop-loss, the price range and the cooldown all equal hand arithmetic.
- **AC4** Rebalancing with 3 coins:
  - threshold and time triggers rebalance to the targets within lot size;
  - IOC orders at the market;
  - "sell all on stop" on and off;
  - the P&L against buy-and-hold of the initial allocation is hand-checked.
- **AC5** Money: bots reserve from spot and return everything on stop; with the three bots, a manual trade and an agent session on shared symbols, every ledger reconciles. Multi-symbol recovery after a restart keeps every symbol's position and resting orders.
- **AC6** The backtest of each bot equals its live behaviour on the same scripted path (same fills, with the matcher differences documented); backtests count as attempts.
- **AC7** Web: the three forms with field errors, the preview levels on the chart, backtest, create, and running bots with their numbers equal to the API; axe finds 0 violations in both themes; no English in Spanish.
- **AC8** All gates pass, and existing single-symbol behaviour is unchanged.

## Progress

- 2026-12-08: spec written.
- 2026-12-08, builder A round 1: Spot Grid and Spot DCA are done on the existing SDK, with no SDK, engine or protocol changes.
  - Files: `bots/{params,grid,dca,numbers}.py`, `application/bots.py`, MCP `bot_tools.py`, REST `/api/bots`, and the guide's Bots section.
  - The `bot.*` names are reserved and written only with `system=True`.
  - 36 tests: AC1, the backtest half of AC2, and AC3. Gates green (1,629).
  - Assumptions:
    - N grids are N intervals (N+1 levels);
    - grid market buys use `quote=`;
    - DCA max orders are 1 to 100, the multipliers 1 to 10 and the cooldown 0 to 86,400 s (not yet checked in the Binance UI);
    - orders from fills are queued and placed on the next candle, because the SDK cannot cancel an order placed in the same candle.
  - Lead re-checked three hand calculations: the grid pair profit of 9.8001, the geometric levels and the preview profit.
- Builder A round 2: one MCP protocol test (`test_f21_mcp.py`); out of room. Multi-symbol was redesigned (see Decisions); a fresh builder does Rebalancing, then the live tests and AC5.
- Builder C: Rebalancing done.
  - `bots/rebalance.py` holds the planner, the wake schedule and the multi-symbol simulator. The `bot.rebalance` driver lives in `agent_run.py` and `agent_runner.py`.
  - 33 tests; 1,663 pass.
  - On the same scripted path, the live session and the simulator give the same six fills and equity 1,150.18.
  - Choices:
    - rebalance sessions loosen the hard limits (100% per order and position, 60 orders an hour, 20 open), because the 30% default refuses the first 50% buy; caps still apply;
    - drift is the share minus the target, in percentage points of the total value;
    - intervals not in the timeframe list become wake counts (30m = 15m × 2, 8h = 4h × 2, 12h = 4h × 3, 3d to 28d = 1d × n);
    - IOC limits are set 1% through the market;
    - the first allocation is forced when nothing is held.
  - Lead re-checked the planner's 52.38% drift and its 525/315/210 targets.
- Builder D: gaps 1 to 6 done; 1,684 tests pass.
  - Rebalance backtests are saved as runs and counted as attempts; the holdout clips every coin.
  - Preview fetches prices from the ticker.
  - Live Grid and DCA fill as the backtest does: live fills at the limit, while the candle matcher can fill better (documented).
  - Funds return fully on stop.
  - On restart, Grid keeps its orders and refills, and resumed fills equal an uninterrupted run; a rebalance session recovers.
  - AC5 shared ledger: Grid, DCA, Rebalance, an agent session and a manual trade reconcile to the cent.
  - REST and MCP tests for rebalance.
  - Bugs fixed:
    - fills at a better price than the limit were not matched to their order;
    - Grid did not refill after a restart;
    - rebalance backtests skipped the attempt counter.
- DCA restart fixed. After a restart, DCA rebuilds its round from the resting orders: the base price is solved from any resting DCA buy (within one tick), and a fixed take-profit gives the average. When nothing rests, it stops and keeps the position, never buying again.
  - 3 tests: mid-round with 2 of 4 DCAs filled, the fixed take-profit only, and the unrecoverable case.
  - Known limits:
    - the trailing peak is lost on restart;
    - a fill at a better price than its limit after a restart is costed at the limit.
- The rebalance backtest's buy-and-hold is now that of the whole first allocation: +14.79% in the test, where BTC alone is +20%. Alpha and beta use it too.
- Web (builder B):
  - the Bots page with the Grid, DCA and Rebalancing tabs;
  - previews on the chart, backtest linked to the run, and Create enabled only after a preview of the same settings;
  - running bots with their numbers and Stop.
  - Also fixed an old Spanish leftover (STOP_LOSS was "Stop").
- Rebalance live numbers: targets, current shares, rebalances done (the first allocation not counted), hold value and P&L against hold.
  - The start prices are stored in the session's rebalance JSON. Older sessions show "none".
  - The numbers come from REST `GET /api/bots/live/{id}` and MCP `start_bot`; MCP `get_live` carries no bot numbers for any bot.
- Gates: 1,690 backend tests; 246 web unit tests; 85 e2e.
- Tester: 50 backend tests and 7 web tests, every number computed by hand:
  - a geometric grid crossing 4 levels twice, and gaps through 3 levels;
  - DCA with multipliers 1.5 and 2, a trailing exit, the cooldown and a second round;
  - a threshold exactly hit (holds), lot-size dust, min-notional;
  - funds, two grids on one symbol, and the AC1 edges.
  - It found 3 bugs, fixed by the lead:
    1. English left in the Spanish DCA and Rebalancing tabs ("Take profit", "Stop loss", "Trailing"), and in two older strings. Now "Toma de ganancias", "Stop de pérdida", "Dinámico" and "Seguimiento", as the existing Spanish says.
    2. The backend's English hint was shown in Spanish errors. Now it shows only in English; other languages show a translated `errorHints.<code>` or nothing.
    3. A numeric choice sent as a JSON float (threshold 10.0) was refused. Choices now match by value.
- Gates after the lead's fixes: 1,740 backend tests; 253 web unit tests; 240.58 KB of gzipped JS; lint, typecheck, ruff and pyright clean.
  - The full e2e passed (85) before those fixes. The reaper stopped its rerun after them; it was rerun after the PC restart: **85 passed**. The fixes changed only `es.json` text and `errors.ts` hints.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest -q backend/tests -k f21
cd web; npx vitest run tests/bots-fields.test.ts tests/bots-forms.test.tsx tests/bots-running.test.tsx tests/f21-tester.test.tsx
npm run build; npx playwright test e2e/f21-bots.spec.ts
```

Manual check: open `/bots`. Pick Spot Grid, set 90 to 110 with 10 grids, Preview (the levels appear on the chart), Backtest (it opens the saved run), then Create. The bot shows in Running bots with its grid profit, APR and runtime; then Stop. Rebalancing starts an agent session (`/agents`).

MCP: `list_bots`, `preview_bot`, `backtest_bot`, `start_bot`. REST: `/api/bots`.

**How it was tested:**

- Grid and DCA:
  - backtest and live on the fake book over scripted paths;
  - the ladder, refills, profit with fees, triggers, take-profit, stop-loss and cooldown, all computed by hand;
  - live fills equal the backtest's;
  - restart recovery, with resting orders and the rebuilt DCA round.
- Rebalancing:
  - the planner, the threshold and time triggers, lot-size floors and IOC orders;
  - sell-all on and off;
  - live equals the simulator (the same six fills);
  - buy-and-hold of the allocation.
- Money (AC5): Grid, DCA, Rebalancing, an agent session and a manual trade on shared coins reconcile to the cent.
- Web:
  - the forms, with field errors on the right inputs;
  - the preview on the chart, backtest, create and stop;
  - the running bots' numbers equal the API;
  - axe finds 0 violations in both themes; no English in Spanish.
- An independent tester added 57 hand-checked tests (see Progress).

**Known limits:**

- Rebalancing runs as an agent session with the `bot.rebalance` driver, not as a sandbox strategy. Generic multi-symbol strategies are not built.
- On a DCA restart the trailing peak is lost. When there is no resting order to rebuild from, the bot stops and keeps the position.
- DCA ranges not given by Binance's help (max orders 1 to 100, multipliers 1 to 10, cooldown up to 1 day) are assumptions.
- MCP `get_live` has no bot numbers; use REST `GET /api/bots/live/{id}` or `start_bot`.

