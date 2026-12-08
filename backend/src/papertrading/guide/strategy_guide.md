# Writing a strategy

A strategy is one Python file with one class. The app calls `on_candle` once per closed candle
and places the orders you ask for. You never call the exchange, and there is no network.

## The format

```python
from pt_sdk import Context, Strategy


class SmaCross(Strategy):
    params = {"fast": 10, "slow": 30, "risk_pct": 95.0}  # defaults; types come from them
    warmup = 30  # candles needed before on_candle runs

    def on_candle(self, ctx: Context) -> None:
        fast = ctx.close[-self.p.fast :].mean()
        slow = ctx.close[-self.p.slow :].mean()
        if fast > slow and ctx.position == 0:
            ctx.buy(percent=self.p.risk_pct)
        elif fast < slow and ctx.position > 0:
            ctx.sell(percent=100)
```

- Subclass `Strategy` (import from `pt_sdk`). Define exactly one such class.
- `params`: optional dict of defaults. The run can override them. An unknown name, or a value of
  a different type than the default, fails at load with `strategy_params`. A float default
  accepts an int.
- `self.p`: the parameters as attributes (`self.p.fast`).
- `warmup`: optional int, default 0. `on_candle` is not called until this many candles are known.
- `on_start(ctx)`: optional. Runs once before the first candle. Orders placed here go out with
  the first candle.
- `on_candle(ctx)`: required. Place orders here.
- `on_fill(ctx, fill)`: optional. Called for each new fill before `on_candle`. See Fills below.
- Allowed imports: the standard library except `os`, `subprocess`, `socket`, `ctypes`,
  `multiprocessing` and `threading`; plus `math`, `numpy` and `pandas`. Anything else fails at
  load with `import_not_allowed`.
- Randomness is deterministic: `random` and `numpy.random` are seeded for each run.
- Keep each call fast. A call that runs longer than the candle timeout (2 seconds by default)
  stops the run with `strategy_timeout`.

## The context (`ctx`)

Everything is about the candle you are deciding on. That candle is the last item of each array.
Nothing after it is visible.

Market data:
- `ctx.time`: open time of the current candle, in milliseconds since the epoch (UTC).
- `ctx.open`, `ctx.high`, `ctx.low`, `ctx.close`, `ctx.volume`: NumPy float arrays of the last
  `max_lookback` candles (default 500), oldest first, newest last. `ctx.close[-1]` is the current
  close. Index only what you know exists: `ctx.close[-30:]` gives fewer values early in a run.
- `ctx.df()`: a pandas DataFrame with the same five columns, indexed by UTC time. Build it only
  when you need it; the arrays are faster.

Portfolio (floats, updated before each candle):
- `ctx.position`: base asset held (for example BTC). `0` when flat. `ctx.position_free`: the part not locked in open sell orders.
- `ctx.cash`: free quote asset (for example USDT).
- `ctx.equity`: cash plus position valued at the current close.
- `ctx.open_orders`: your resting orders, one dict each, with the keys `order_id`,
  `client_order_id`, `symbol`, `side`, `type`, `time_in_force`, `orig_qty`, `price`,
  `stop_price`, `trailing_delta`, `status`, `executed_qty`. `status` is one of `NEW`,
  `PARTIALLY_FILLED`, `FILLED`, `CANCELED`, `REJECTED`, `EXPIRED`. Amounts and prices are floats
  (`price` and `stop_price` are `None` when the order has none).
- `ctx.fills`: fills since the last candle, one dict each, with the keys `trade_id`,
  `order_id`, `symbol`, `side`, `price`, `qty`, `quote_qty`, `commission`, `commission_asset`,
  `is_maker`, `time`. `on_fill` receives the same dict.
- `ctx.rejected`: orders that the app refused on the last candle, as dicts with `code` and
  `message`. Read this after a bad order.

Symbol (Decimal values):
- `ctx.symbol.base`, `ctx.symbol.quote`: asset names.
- `ctx.symbol.tick`: price step. `ctx.symbol.step`: quantity step. `ctx.symbol.min_qty`:
  smallest quantity. `ctx.symbol.min_notional`: smallest order value in quote.

Memory and output:
- `ctx.state`: a dict that stays for the whole run. Use it for counters and flags:
  `ctx.state["bars"] = ctx.state.get("bars", 0) + 1`.
- `ctx.log(message)`: keeps a line for the run. The first 200 lines are kept.

## Orders

Place orders with `ctx.buy(...)` and `ctx.sell(...)`. Each call returns a local id such as
`"s3"`. Orders are sent to the app after `on_candle` returns, in the order you called them.

Give exactly one size:
- `quantity=` the base amount.
- `percent=` a share of your money. For buys it is `percent` of `ctx.cash`. For sells it is
  `percent` of `ctx.position_free`. Rounded down to the quantity step. It can still be below the
  symbol minimum (see Minimum orders).
- `quote=` the amount of quote asset to spend. Market buys only. Rounded down to 8 decimals.

The order type follows the other arguments:

| Arguments | Type |
|---|---|
| none | MARKET |
| `price=` | LIMIT (`maker=True` gives LIMIT_MAKER, which must not take liquidity) |
| `stop=` | STOP_LOSS |
| `stop=` and `price=` | STOP_LOSS_LIMIT |
| `stop=` and `take_profit=` | OCO pair: one local id, two legs, one fills and cancels the other |
| `take_profit=` | TAKE_PROFIT |
| `take_profit=` and `price=` | TAKE_PROFIT_LIMIT |
| `trailing=` (basis points) | a trailing stop; `stop=` sets when it becomes active |

- `tif="GTC"`, `"IOC"` or `"FOK"`: only with `price=`. Default `GTC`.
- `ctx.cancel(order_id)` cancels an order. Pass the local id from `buy` or `sell`, or an
  `order_id` from `ctx.open_orders`. `ctx.cancel_all()` cancels every open order. Cancelled orders free their funds at once, so a
  `percent=` order placed after the cancel in the same candle can use them.

Examples:

```python
ctx.buy(quantity=0.01)  # market, 0.01 base
ctx.buy(quote=50)  # market, spend 50 quote
ctx.buy(percent=50, price=ctx.close[-1] * 0.99)  # limit at 1% below the close
ctx.sell(percent=100, stop=ctx.close[-1] * 0.95)  # stop-loss 5% below the close
ctx.sell(percent=100, trailing=500)  # trailing stop, 5%
```

Rules that raise `order_args` at once (the run stops):
- zero or more than one of `quantity`, `quote`, `percent`;
- `quote=` on a sell, or on a limit or stop order;
- `percent` outside 0 to 100, or one that rounds to zero quantity;
- `maker=True` without `price=`, or with `stop=`, `take_profit=` or `trailing=`;
- `tif=` on a `maker=True` order, or without `price=`;
- an OCO whose prices are on the wrong side (sell: `take_profit` above `stop`; buy: below);
- `trailing=` with an OCO pair;
- a quantity below the minimum (see Minimum orders).

## Minimum orders

Each order must meet the symbol minimums: quantity at least `min_qty`, and quantity times price
(the limit price, or `ctx.close[-1]` for market orders) at least `min_notional`. The SDK checks
this after rounding and raises `order_args` with the smallest valid quantity in the hint, so
nothing invalid is sent. Check `ctx.cash` or `ctx.position` before you size.

## Exits

- Keep one exit order per position. Before placing a new exit, cancel the old one:
  `ctx.cancel_all()` (or `ctx.cancel(order_id)` for one order), then place the exit.
- `stop=` and `take_profit=` in one call make an OCO pair: when one leg fills, the other is
  cancelled. For a sell, `take_profit` must be above `stop`; for a buy, below.
- `trailing=` with `stop=` as the activation price: the trailing stop starts when price reaches
  `stop`. Without `stop=` it starts at once.
- Exit on the next candle when the old exit has filled: check `ctx.position` and
  `ctx.open_orders` before you place one.

## How fills work

- A market order placed on candle N fills at the open of candle N+1, with slippage against you
  (2 basis points by default). Fees are charged on every fill.
- A limit buy fills only when a later candle's low goes strictly below the limit. A low equal to
  the limit does not fill. A sell fills when the high goes strictly above the limit.
- A stop-loss triggers when price crosses the stop. If the open is already past the stop, the
  order fills at the open (a gap). Otherwise it fills at the stop, plus slippage.
- Inside one candle, when a stop and a target can both trigger, the worse outcome is assumed.
  With `bar_magnifier` on, the smaller candles decide, unless they are missing or show both.
- Orders never fill on the candle where they were placed.
- The SDK checks the minimums before sending. The app checks the tick and step too. A rejected
  order appears in `ctx.rejected` on the next candle with `code` and `message`.

## Common mistakes

| Code | Meaning and fix |
|---|---|
| `strategy_syntax` | Python does not parse. The line is given. Fix the syntax. |
| `strategy_no_class` | No `Strategy` subclass, or it has no `on_candle`. Define `class X(Strategy)` with `on_candle`. |
| `strategy_params` | A parameter name or type does not match `params`. Use the names and types of the defaults. |
| `import_not_allowed` | An import is outside the allowed list. Use `math`, `numpy`, `pandas` or the standard library. |
| `strategy_exception` | The code raised at the given line. The hint says what usually causes it. |
| `strategy_timeout` | `on_candle` took too long. Remove loops that never end, or do less per candle. |
| `strategy_memory` | Too much memory (512 MB by default). Use smaller arrays or a smaller `max_lookback`. |
| `order_args` | The order arguments are not valid. The hint says which rule failed. |

Common causes:
- Indexing past the data: `ctx.close[-50]` on the first candles raises `IndexError`. Set
  `warmup` to the largest window you use.
- Float money math: `ctx.cash` and `ctx.position` are floats. Use `ctx.buy(percent=...)`
  instead of computing quantities when you can.
- Limit prices far from the market never fill. Price relative to `ctx.close[-1]`.
- Using `ctx.buy` with a `quote=` on a sell: use `quantity=` or `percent=`.
- Calling `ctx.cancel` on an id you never got: keep the ids you need in `ctx.state`.

## Example: RSI mean reversion with a stop

```python
import numpy as np

from pt_sdk import Context, Strategy


def rsi(close: np.ndarray, period: int) -> float:
    if close.size <= period:
        return 50.0
    deltas = np.diff(close[-(period + 1) :])
    gain = float(np.clip(deltas, 0, None).mean())
    loss = float(np.clip(-deltas, 0, None).mean())
    return 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)


class RsiMeanReversion(Strategy):
    params = {"period": 14, "oversold": 30.0, "overbought": 70.0, "stop_bps": 500, "risk_pct": 95.0}
    warmup = 30

    def on_candle(self, ctx: Context) -> None:
        value = rsi(ctx.close, self.p.period)
        if ctx.position == 0:
            if value < self.p.oversold:
                ctx.buy(percent=self.p.risk_pct)
        elif value > self.p.overbought:
            ctx.cancel_all()  # frees the base held by the stop, so the sell below can use it
            ctx.sell(percent=100)
        elif not ctx.open_orders:
            ctx.sell(percent=100, stop=float(ctx.close[-1]) * (1 - self.p.stop_bps / 10_000))
```

## Example: a limit entry that rests

```python
from pt_sdk import Context, Strategy


class DipBuyer(Strategy):
    params = {"dip_pct": 1.0, "risk_pct": 50.0}
    warmup = 2

    def on_candle(self, ctx: Context) -> None:
        if ctx.position == 0 and not ctx.open_orders:
            ctx.buy(
                percent=self.p.risk_pct, price=float(ctx.close[-1]) * (1 - self.p.dip_pct / 100)
            )
```

## Testing honestly

A rule that looks good on one history can be luck. If you try many parameter sets on the same
candles and keep the best, the result is biased upward. Use a holdout period that you did not
tune on, and check the result there. Whether to keep a holdout is your choice.

## Bots

Three preset bots use Binance's settings. You do not write their code: call `list_bots` for the
parameters, ranges and defaults, `preview_bot` to see the levels and funds before anything runs,
`backtest_bot` to test them on stored candles, and `start_bot` to run one live with reserved funds.
`get_live` and `stop_live` watch and stop them.

- `grid` (Spot Grid): investment, lower and upper price, grids (2 to 150, arithmetic or
  geometric), optional trigger, stop-loss and take-profit prices, sell base on stop. It buys the
  base above the price at market, then rests a limit buy on each level below and a limit sell on
  each level above. A fill refills one level up (after a buy) or one level down (after a sell).
  Outside the range nothing new is placed.
- `dca` (Spot DCA): base order, DCA order (quote), price deviation (0.1 to 15 %), max DCA orders,
  deviation and size multipliers, take profit (fixed or trailing), optional stop-loss, trigger
  price, lower and upper price, cooldown. Each DCA order is a limit buy at its trigger price;
  outside the range only the base order runs.
- `rebalance` (Rebalancing): 2 to 10 coins with target percentages (sum 100) and a quote
  currency, investment, a trigger (threshold, or time with an interval) and optional stop-loss and
  take-profit on portfolio value. It runs as an agent session with no model: at each wake it
  compares every coin's share with its target and, when the drift is above the threshold, sells
  then buys with IOC limits at the market. It is not a strategy: `preview_bot` takes `prices` (one
  per coin, by symbol), `backtest_bot` and `start_bot` take the coins from `params`, and the live
  run is an agent session (`get_agent`, `stop_agent`).

Bot numbers come with each backtest and live run: grid profit (completed buy-sell pairs after
fees), floating P&L, total P&L, APR, runtime and matched trades for grid; rounds completed,
average entry and DCA orders in the open round for DCA.

The bots' versions are named `bot.grid` and `bot.dca`. They are written by the app only:
`save_strategy` refuses those names. You can read them, for example `get_guide` or `run_backtest`
with `strategy="bot.grid"`.

## Sweeps

`run_sweep` runs a grid of parameters; each combination is an attempt. An `isolated_peak` warning means it stands alone: check it on the holdout.

## Agents

An agent session is a driver outside the app that trades a sub-wallet of its own under hard
limits. Its orders go to the live matcher, never to spot, and every decision is journaled.
Start one with `start_agent`; it reserves the budget and runs until you stop it or a limit does.

External driver loop (your model does the deciding):

```
id = start_agent(symbols=["BTCUSDT"], quote="200", timeframe="15m")
wake = wait for an agent_wake event for id (get_events)
brief = get_briefing(agent_id=id)   # the session block: budget, positions, limits, last decisions
action, why = decide(brief)         # buy, sell, hold, cancel or adjust, with a reason of 600 characters at most
place_order(..., agent_id=id) if action trades
log_decision(agent_id=id, action=action, reasoning=why, confidence="0.6")
```

The limits (`get_agent` shows them) refuse an order past its boundary with code `agent_limit`
and a hint. Five refusals in an hour pause the session. The LLM can only tighten limits; the
person loosens them. A daily loss pauses until 00:00 UTC; a total loss stops and sells.

## Judging an agent

`get_agent_report(agent_id)` grades a session on the same numbers as a backtest: forward return,
drawdown, Sharpe, Sortino, Calmar, win rate, profit factor and exposure. It also shows each
decision's outcome: the hit rate 1 hour and 4 hours after it, the calibration by confidence, the
P&L of its orders, and buy-and-hold over the same period and budget. Pass `baseline_strategy` to
backtest a saved strategy over that period and compare it.

A hit is a call that the market followed: a buy or start is right when the price rose, a sell or
stop when it fell. A hold is right when the move stays inside 0.5%. Outcomes that are not due yet
are null, and so are outcomes whose candles are missing.

Read the warnings before the numbers. Fewer than 30 scored decisions, fewer than 3 days, or an
excess return inside one standard error of the daily noise mean the result is not yet evidence of
skill. `compare_modes(symbol, start, end)` puts strategy runs, trade sessions and supervisor
sessions on one symbol side by side for the same period.
