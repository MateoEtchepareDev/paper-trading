"""Spot DCA (dollar-cost averaging): the round maths and the strategy source the sandbox runs.

A round (Binance-style settings):
- a base order buys the base coin at market for base_order quote;
- DCA order k (k = 1..max) is a limit buy at the trigger price
    trigger_k = base_fill_price * (1 - cumulative_deviation_k / 100)
  where deviation_j = price_deviation * deviation_multiplier^(j - 1) and the cumulative sum runs
  from j = 1 to k. Its size is dca_order * dca_size_multiplier^(k - 1) quote;
- after each fill the take-profit is re-set from the average entry (fixed: a limit sell at
  average * (1 + take_profit / 100); trailing: a market sell when the price falls trailing_pct
  from its peak, once the target is reached);
- stop-loss: when the price falls to average * (1 - stop_loss / 100) the bot cancels and sells
  everything and stops for good;
- after the round ends, the next one starts after cooldown_s seconds.

Outside the lower/upper range only the base order runs: DCA orders are placed only inside it.
Fees are taken from the base bought (0.1%), so the base held is the fill quantity less the fee.
"""

from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

from papertrading.bots.params import DCA, strategy_params, validate_bot_params


@dataclass(frozen=True, slots=True)
class DcaLevel:
    index: int
    trigger: Decimal
    size: Decimal
    cumulative_pct: Decimal


def dca_levels(
    base_price: Decimal,
    price_deviation: Decimal,
    deviation_multiplier: Decimal,
    dca_order: Decimal,
    size_multiplier: Decimal,
    max_orders: int,
    lower: Decimal | None = None,
    upper: Decimal | None = None,
) -> list[DcaLevel]:
    """The DCA trigger prices and sizes after a base order filled at base_price."""
    levels: list[DcaLevel] = []
    cumulative = Decimal(0)
    step = price_deviation
    for k in range(1, max_orders + 1):
        if k > 1:
            step = step * deviation_multiplier
        cumulative += step
        trigger = base_price * (1 - cumulative / Decimal(100))
        if trigger <= 0:
            break
        if (lower is not None and trigger < lower) or (upper is not None and trigger > upper):
            continue
        size = dca_order * size_multiplier ** (k - 1)
        levels.append(DcaLevel(k, trigger, size, cumulative))
    return levels


def _floor(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _ceil(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def dca_params(raw: dict[str, object]) -> dict[str, object]:
    """Validated settings in the form the sandbox takes."""
    return strategy_params(DCA, validate_bot_params(DCA, raw))


DCA_CODE = '''\
"""Spot DCA bot (Binance-style settings). Built into papertrading; do not edit by hand."""

from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

from pt_sdk import Context, Strategy


def _floor(value, step):
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _ceil(value, step):
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def _key(price):
    return round(float(price), 8)


def _base_for(prices, pcts, tick):
    """The base price (to within one tick) that puts each price on its trigger, or None."""
    low = None
    high = None
    for price, pct in zip(prices, pcts):
        factor = 1 - pct / 100
        if factor <= 0:
            return None
        low_bound = price / factor
        high_bound = (price + tick) / factor
        low = low_bound if low is None else max(low, low_bound)
        high = high_bound if high is None else min(high, high_bound)
    if low is None or high is None or low >= high:
        return None
    return low


class DcaBot(Strategy):
    params = {
        "base_order": 0.0,
        "dca_order": 0.0,
        "price_deviation": 1.0,
        "max_dca_orders": 5,
        "deviation_multiplier": 1.0,
        "dca_size_multiplier": 1.0,
        "take_profit": 1.0,
        "take_profit_type": "fixed",
        "trailing_pct": None,
        "stop_loss": None,
        "trigger_price": None,
        "lower_price": None,
        "upper_price": None,
        "cooldown_s": 60,
    }
    warmup = 0

    def on_start(self, ctx: Context) -> None:
        self.phase = "wait"
        self.triggered = self.p.trigger_price is None
        self.round = 0
        self.end_time = None
        self.pending = {}
        self.round_over = False
        self.absorbed = set()
        self._reset_round()

    def _reset_round(self) -> None:
        self.cost = Decimal(0)
        self.net = Decimal(0)
        self.dca_filled = 0
        self.base_price = None
        self.tp_local = None
        self.armed = False
        self.peak = None
        self.average = None
        self.tp_dirty = False
        self.place_dca = False

    def _in_range(self, price: Decimal) -> bool:
        p = self.p
        if p.lower_price is not None and price < Decimal(str(p.lower_price)):
            return False
        return not (p.upper_price is not None and price > Decimal(str(p.upper_price)))

    def on_candle(self, ctx: Context) -> None:
        """Orders are placed here, never in on_fill, so the exit below sees every resting order."""
        self._recover_if_restarted(ctx)
        if self.phase == "stopped":
            return
        if self.round_over:
            self.round_over = False
            self._finish_round(ctx)
        if self.phase == "wait":
            self._maybe_start(ctx)
        elif self.phase == "holding":
            self._holding(ctx)

    def _finish_round(self, ctx: Context) -> None:
        ctx.cancel_all()
        self.pending = {}
        self.round += 1
        self.end_time = ctx.time
        self._reset_round()
        self.phase = "wait"

    def _maybe_start(self, ctx: Context) -> None:
        trigger = self.p.trigger_price
        if not self.triggered and trigger is not None:
            if float(ctx.low[-1]) <= trigger <= float(ctx.high[-1]):
                self.triggered = True
        if not self.triggered:
            return
        if self.end_time is not None:
            if ctx.time < self.end_time + int(self.p.cooldown_s) * 1000:
                return
        ctx.buy(quote=format(Decimal(str(self.p.base_order)), "f"))
        self.phase = "base"

    def _holding(self, ctx: Context) -> None:
        p = self.p
        low = Decimal(str(ctx.low[-1]))
        high = Decimal(str(ctx.high[-1]))
        if p.stop_loss is not None and low <= self.average * (1 - Decimal(str(p.stop_loss)) / 100):
            ctx.cancel_all()
            self._sell_all(ctx)
            self.phase = "exiting_stop"
            return
        if p.take_profit_type == "trailing":
            target = self.average * (1 + Decimal(str(p.take_profit)) / 100)
            if not self.armed and high >= target:
                self.armed = True
                self.peak = high
            if self.armed:
                self.peak = max(self.peak, high)
                trail = Decimal(str(p.trailing_pct)) / 100
                if low <= self.peak * (1 - trail):
                    ctx.cancel_all()
                    self._sell_all(ctx)
                    self.phase = "exiting"
                    return
        if self.place_dca:
            self.place_dca = False
            self._place_dca_orders(ctx)
        if self.tp_dirty:
            self.tp_dirty = False
            self._place_take_profit(ctx)

    def _sell_all(self, ctx: Context) -> None:
        held = _floor(Decimal(str(ctx.position_free)), ctx.symbol.step)
        if held > 0:
            ctx.sell(quantity=format(held, "f"))

    def on_fill(self, ctx: Context, fill: dict) -> None:
        self._recover_if_restarted(ctx)
        if fill["trade_id"] in self.absorbed:
            return
        if self.phase == "base" and fill["side"] == "BUY":
            self._base_filled(ctx, fill)
            return
        tag = self._take_pending(fill)
        if tag is None and fill["side"] == "SELL" and self.phase in ("exiting", "exiting_stop"):
            tag = ("exit",) if self.phase == "exiting" else ("stop",)
        if tag is None:
            return
        kind = tag[0]
        if kind == "dca":
            self._dca_filled(ctx, fill)
        elif kind in ("tp", "exit"):
            self.round_over = True
        elif kind == "stop":
            self.phase = "stopped"

    def _take_pending(self, fill: dict):
        """The resting order a fill belongs to. A buy fills at or below its limit and a sell at or
        above it, and a fill may improve on the limit (the candle matcher fills at the candle's
        price), so the order is the nearest limit on the far side of the fill price."""
        side = fill["side"]
        price = float(fill["price"])
        limits = [key[1] for key in self.pending if key[0] == side]
        if side == "BUY":
            found = [p for p in limits if p >= price]
            pick = min(found) if found else None
        else:
            found = [p for p in limits if p <= price]
            pick = max(found) if found else None
        if pick is None:
            return None
        return self.pending.pop((side, pick))

    def _base_filled(self, ctx: Context, fill: dict) -> None:
        self.cost += Decimal(str(fill["quote_qty"]))
        self.net += self._net_qty(ctx, fill)
        self.base_price = Decimal(str(fill["price"]))
        self.phase = "holding"
        self.average = self.cost / self.net
        self.place_dca = True
        self.tp_dirty = True

    def _dca_filled(self, ctx: Context, fill: dict) -> None:
        self.cost += Decimal(str(fill["quote_qty"]))
        self.net += self._net_qty(ctx, fill)
        self.dca_filled += 1
        self.average = self.cost / self.net
        self.tp_dirty = True

    def _net_qty(self, ctx: Context, fill: dict) -> Decimal:
        qty = Decimal(str(fill["qty"]))
        if fill["commission_asset"] == ctx.symbol.base:
            qty -= Decimal(str(fill["commission"]))
        return qty

    def _cumulative(self) -> list[Decimal]:
        """The cumulative deviation in percent of DCA order 1, 2, ... (the trigger distances)."""
        dev = Decimal(str(self.p.price_deviation))
        mult = Decimal(str(self.p.deviation_multiplier))
        out: list[Decimal] = []
        total = Decimal(0)
        step = dev
        for k in range(int(self.p.max_dca_orders)):
            if k > 0:
                step = step * mult
            total += step
            out.append(total)
        return out

    def _place_dca_orders(self, ctx: Context) -> None:
        p = self.p
        base = self.base_price
        size_mult = Decimal(str(p.dca_size_multiplier))
        dca = Decimal(str(p.dca_order))
        for k, cumulative in enumerate(self._cumulative(), start=1):
            trigger = _floor(base * (1 - cumulative / 100), ctx.symbol.tick)
            if trigger <= 0:
                break
            if not self._in_range(trigger):
                continue
            size = dca * size_mult ** (k - 1)
            qty = _floor(size / trigger, ctx.symbol.step)
            if qty <= 0:
                continue
            ctx.buy(quantity=format(qty, "f"), price=format(trigger, "f"))
            self.pending[("BUY", _key(trigger))] = ("dca", k)

    def _place_take_profit(self, ctx: Context) -> None:
        if self.p.take_profit_type != "fixed":
            return
        if self.tp_local is not None:
            ctx.cancel(self.tp_local)
        held = _floor(self.net, ctx.symbol.step)
        target = _ceil(self.average * (1 + Decimal(str(self.p.take_profit)) / 100), ctx.symbol.tick)
        if held <= 0:
            return
        self.tp_local = ctx.sell(quantity=format(held, "f"), price=format(target, "f"))
        self.pending[("SELL", _key(target))] = ("tp",)

    def _holds(self, ctx: Context) -> bool:
        """A position of at least one lot, or a resting order. A residue below one lot is the
        dust the exits leave, not a round."""
        return _floor(Decimal(str(ctx.position)), ctx.symbol.step) > 0 or bool(ctx.open_orders)

    def _recover_if_restarted(self, ctx: Context) -> None:
        """A restarted run has no memory of its round, but the venue still holds the position and
        the resting orders. Rebuild the round from them, or stop with the position kept. Nothing
        here places an order, so a restart never starts a second round on top of the first. A
        sell that filled in the restart step ended the round: the cooldown starts from it."""
        if self.phase != "wait":
            return
        if not self._holds(ctx):
            if any(fill["side"] == "SELL" for fill in ctx.fills):
                self.absorbed = {fill["trade_id"] for fill in ctx.fills}
                self.end_time = ctx.time
            return
        self.absorbed = {fill["trade_id"] for fill in ctx.fills}
        self.triggered = True
        buys = sorted(
            (o for o in ctx.open_orders if o["side"] == "BUY"),
            key=lambda o: -float(o["price"]),
        )
        sells = [o for o in ctx.open_orders if o["side"] == "SELL"]
        if buys:
            rebuilt = self._rebuild_dca_round(ctx, buys, sells)
        else:
            rebuilt = self._rebuild_from_take_profit(ctx, sells)
        if not rebuilt:
            self.phase = "stopped"
            ctx.log("DCA could not recover its round after a restart; the position is kept")

    def _rebuild_dca_round(self, ctx: Context, buys: list, sells: list) -> bool:
        """The resting DCA buys are the orders after the filled ones (lower index, higher price).
        Only a count of filled orders that puts every resting price on its trigger is taken; with
        more than one such count, the resting fixed take profit decides."""
        net = Decimal(str(ctx.position))
        if net <= 0:
            return False
        fits = self._fits(ctx, [Decimal(str(o["price"])) for o in buys])
        if len(fits) > 1 and sells and self.p.take_profit_type == "fixed":
            target = Decimal(str(sells[0]["price"]))
            fits = [fit for fit in fits if self._take_profit_of(ctx, fit[0], fit[1]) == target]
        if len(fits) != 1:
            return False
        filled, base = fits[0]
        self.base_price = base
        self.dca_filled = filled
        self.cost = self._cost(ctx, filled, base)
        self.net = net
        self.average = self.cost / net
        self.phase = "holding"
        self.place_dca = False
        self.tp_dirty = True
        self.tp_local = sells[0]["order_id"] if sells else None
        for index, order in enumerate(buys):
            self.pending[("BUY", _key(order["price"]))] = ("dca", filled + index + 1)
        return True

    def _rebuild_from_take_profit(self, ctx: Context, sells: list) -> bool:
        """With no DCA order resting, the fixed take profit is the only order: its price gives the
        average, and the position is the net."""
        net = Decimal(str(ctx.position))
        if self.p.take_profit_type != "fixed" or not sells or net <= 0:
            return False
        target = Decimal(str(sells[0]["price"]))
        self.net = net
        self.average = target / (1 + Decimal(str(self.p.take_profit)) / 100)
        self.cost = self.average * net
        self.phase = "holding"
        self.place_dca = False
        self.tp_dirty = False
        self.tp_local = sells[0]["order_id"]
        self.pending[("SELL", _key(target))] = ("tp",)
        return True

    def _fits(self, ctx: Context, prices: list) -> list:
        """(filled count, base price) for each count that fits the resting prices."""
        cumulative = self._cumulative()
        fits = []
        for filled in range(len(cumulative) - len(prices) + 1):
            base = _base_for(prices, cumulative[filled : filled + len(prices)], ctx.symbol.tick)
            if base is not None:
                fits.append((filled, base))
        return fits

    def _cost(self, ctx: Context, filled: int, base: Decimal) -> Decimal:
        """The quote of the round: the base order, and each filled DCA order bought at its trigger
        for the quantity its size buys (the fill charges the same)."""
        dca = Decimal(str(self.p.dca_order))
        size_mult = Decimal(str(self.p.dca_size_multiplier))
        cumulative = self._cumulative()
        cost = Decimal(str(self.p.base_order))
        for k in range(1, filled + 1):
            trigger = _floor(base * (1 - cumulative[k - 1] / 100), ctx.symbol.tick)
            cost += _floor(dca * size_mult ** (k - 1) / trigger, ctx.symbol.step) * trigger
        return cost

    def _take_profit_of(self, ctx: Context, filled: int, base: Decimal) -> Decimal:
        average = self._cost(ctx, filled, base) / Decimal(str(ctx.position))
        return _ceil(average * (1 + Decimal(str(self.p.take_profit)) / 100), ctx.symbol.tick)
'''
