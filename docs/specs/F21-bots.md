# F21 Bots: Spot Grid, Spot DCA, Rebalancing

Status: in progress. Requirements: R2, R22 ([exchange-parity.md](../exchange-parity.md) "Trading bots"). Depends on F09, F10, F16 and F19.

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
- **Multi-symbol runs** for Rebalancing:
  - a live run and a backtest may take several symbols that share one quote currency, with one reserved wallet;
  - candles are aligned by time;
  - the SDK gets the view of each symbol.
  - Grid and DCA stay single-symbol.
  - Extend the engine and LiveRun minimally; single-symbol behaviour is unchanged (all existing tests pass).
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
backend/src/papertrading/domain/engine/* , application/live_runner.py, live_control.py   # multi-symbol, minimal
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

## Result

_Not finished._
