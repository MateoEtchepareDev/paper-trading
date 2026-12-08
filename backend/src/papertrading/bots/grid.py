"""Spot Grid: the price levels, the preview numbers and the strategy source the sandbox runs.

Model (Binance Spot Grid, as far as the settings go):
- N grids give N + 1 price levels from the lower to the upper price (levels 0..N).
- Each interval k (between level k and level k + 1) holds investment / N quote. Its base quantity
  is floor((investment / N) / level_k, step): bought at level k, sold at level k + 1.
- At start the bot buys at market the base for the sells above the price, then rests a limit sell
  on each level above and a limit buy on each level below.
- A buy fill (net of base fee) rests a sell one level up; a sell fill rests a buy one level down.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from papertrading.bots.params import GRID, strategy_params, validate_bot_params

FEE_RATE = Decimal("0.001")
_EIGHT = Decimal("0.00000001")
ARITHMETIC = "arithmetic"
GEOMETRIC = "geometric"


@dataclass(frozen=True, slots=True)
class GridPreview:
    levels: list[Decimal]
    quote_per_grid: Decimal
    profit_per_grid_gross: Decimal
    profit_per_grid_net: Decimal
    funds_needed: Decimal
    base_to_buy: Decimal


def grid_levels(
    lower: Decimal, upper: Decimal, grids: int, mode: str, tick: Decimal = _EIGHT
) -> list[Decimal]:
    """Levels 0..grids from lower to upper, each floored to the price tick (orders need it)."""
    if mode == GEOMETRIC:
        ratio = upper / lower
        raw = [lower * ratio ** (Decimal(i) / Decimal(grids)) for i in range(grids + 1)]
    else:
        step = (upper - lower) / Decimal(grids)
        raw = [lower + step * i for i in range(grids + 1)]
    return [_floor(price, tick) for price in raw]


def _floor(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def grid_preview(
    raw: Mapping[str, object],
    reference: Decimal,
    base_step: Decimal = _EIGHT,
    tick: Decimal = _EIGHT,
) -> GridPreview:
    """The levels and the per-grid profit for the settings, at the reference (current) price.

    The profit of one grid is the buy at level k and the sell at level k + 1 of the same base
    quantity. Gross is before fees. The 0.1% maker fee on the buy is taken in base, so it is valued
    at the sell price, and the 0.1% fee on the sell is taken in quote."""
    values = validate_bot_params(GRID, raw)
    lower = Decimal(str(values["lower_price"]))
    upper = Decimal(str(values["upper_price"]))
    grids = int(str(values["grids"]))
    investment = Decimal(str(values["investment"]))
    levels = grid_levels(lower, upper, grids, str(values["mode"]), tick)
    quote_per_grid = investment / Decimal(grids)
    buy_level, sell_level = levels[0], levels[1]
    base_qty = _floor(quote_per_grid / buy_level, base_step)
    gross = base_qty * (sell_level - buy_level)
    buy_fee = base_qty * FEE_RATE * sell_level
    received = base_qty * (Decimal(1) - FEE_RATE)
    sell_fee = received * sell_level * FEE_RATE
    net = gross - buy_fee - sell_fee
    funds = _funds_needed(levels, quote_per_grid, base_step, reference)
    return GridPreview(
        levels=levels,
        quote_per_grid=quote_per_grid,
        profit_per_grid_gross=gross,
        profit_per_grid_net=net,
        funds_needed=funds,
        base_to_buy=_base_to_buy(levels, quote_per_grid, base_step, reference),
    )


def _start_count(levels: list[Decimal], reference: Decimal) -> int:
    """Intervals at or above the price: their base is bought at market when the grid starts."""
    return sum(1 for k in range(len(levels) - 1) if levels[k + 1] > reference)


def _base_to_buy(
    levels: list[Decimal], quote_per_grid: Decimal, step: Decimal, reference: Decimal
) -> Decimal:
    return _floor(quote_per_grid / reference, step) * _start_count(levels, reference)


def _funds_needed(
    levels: list[Decimal], quote_per_grid: Decimal, step: Decimal, reference: Decimal
) -> Decimal:
    quote = Decimal(0)
    for k in range(len(levels) - 1):
        if levels[k + 1] <= reference:
            quote += _floor(quote_per_grid / levels[k], step) * levels[k]
    return quote + _base_to_buy(levels, quote_per_grid, step, reference) * reference


GRID_CODE = '''\
"""Spot Grid bot (Binance-style settings). Built into papertrading; do not edit by hand."""

from decimal import ROUND_DOWN, Decimal

from pt_sdk import Context, Strategy


def _floor(value, step):
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _key(price):
    return round(float(price), 8)


class GridBot(Strategy):
    params = {
        "investment": 0.0,
        "lower_price": 0.0,
        "upper_price": 0.0,
        "grids": 10,
        "mode": "arithmetic",
        "trigger_price": None,
        "stop_loss": None,
        "take_profit": None,
        "sell_base_on_stop": False,
    }
    warmup = 0

    def on_start(self, ctx: Context) -> None:
        p = self.p
        lower = Decimal(str(p.lower_price))
        upper = Decimal(str(p.upper_price))
        n = int(p.grids)
        self.phase = "wait"
        self.pending = {}
        self.queued = []
        self.start_plan = []
        self.levels = []
        self.qty = []
        if lower <= 0 or upper <= lower or n < 2:
            return
        if p.mode == "geometric":
            ratio = upper / lower
            raw = [lower * ratio ** (Decimal(i) / Decimal(n)) for i in range(n + 1)]
        else:
            step = (upper - lower) / Decimal(n)
            raw = [lower + step * i for i in range(n + 1)]
        self.levels = [_floor(price, ctx.symbol.tick) for price in raw]
        self.lower = lower
        self.upper = upper
        self.quote_per_grid = Decimal(str(p.investment)) / Decimal(n)
        self.qty = [_floor(self.quote_per_grid / lv, ctx.symbol.step) for lv in self.levels[:-1]]

    def on_candle(self, ctx: Context) -> None:
        if self.phase == "stopped" or not self.levels:
            return
        self._recover_if_restarted(ctx)
        close = Decimal(str(ctx.close[-1]))
        inside = self.lower <= close <= self.upper
        if self.phase == "wait":
            if self._triggered(ctx) and inside:
                self._start(ctx, close)
            return
        if self.phase not in ("start_sent", "running"):
            return
        if self._exit_hit(ctx):
            self._stop(ctx)
            return
        if inside and self.queued:
            queued, self.queued = self.queued, []
            for side, level, qty in queued:
                self._rest(ctx, side, level, qty)

    def on_fill(self, ctx: Context, fill: dict) -> None:
        """Only queue the orders a fill calls for: they are placed in on_candle, after the exit
        check, so a stop cancels them too and the SDK sees every order it has to cancel."""
        self._recover_if_restarted(ctx)
        if self.phase == "start_sent" and fill["side"] == "BUY" and not fill["is_maker"]:
            self._queue_start_sells(ctx, fill)
            return
        level, side = self._take_pending(fill)
        if level is None or self.phase != "running":
            return
        if side == "BUY":
            if level + 1 <= len(self.levels) - 1:
                self.queued.append(("SELL", level + 1, self._net_base(ctx, fill)))
        elif level - 1 >= 0:
            self.queued.append(("BUY", level - 1, self.qty[level - 1]))

    def _recover_if_restarted(self, ctx: Context) -> None:
        """A restarted run starts with no memory, but the venue still holds its resting orders.
        When the first callback sees open orders in the wait phase, rebuild the order-to-level map
        from them, and from this step's fills (an order that filled at the restart), and run on."""
        if self.phase != "wait" or not ctx.open_orders:
            return
        self.phase = "running"
        for order in ctx.open_orders:
            level = self._level_index(float(order["price"]))
            if level is not None:
                self.pending[(order["side"], _key(order["price"]))] = (level, order["side"])
        for fill in ctx.fills:
            limit = self._limit_of(fill["side"], float(fill["price"]))
            if limit is not None:
                self.pending[(fill["side"], limit[1])] = (limit[0], fill["side"])

    def _level_index(self, price: float) -> int | None:
        for index, level in enumerate(self.levels):
            if _key(level) == _key(price):
                return index
        return None

    def _limit_of(self, side: str, price: float) -> tuple[int, float] | None:
        """The level and limit a fill belongs to, as _take_pending finds them."""
        found = [
            (index, _key(level))
            for index, level in enumerate(self.levels)
            if (level >= price if side == "BUY" else level <= price)
            and (index < len(self.levels) - 1 if side == "BUY" else index > 0)
        ]
        if not found:
            return None
        return min(found, key=lambda item: item[1]) if side == "BUY" else max(
            found, key=lambda item: item[1]
        )

    def _take_pending(self, fill: dict) -> tuple:
        """The resting order a fill belongs to. A buy fills at or below its limit and a sell at or
        above it, and a fill may improve on the limit (the candle matcher fills at the candle's
        price), so the order is the nearest level on the far side of the fill price."""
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
            return None, None
        return self.pending.pop((side, pick))

    def _triggered(self, ctx: Context) -> bool:
        trigger = self.p.trigger_price
        if trigger is None:
            return True
        return float(ctx.low[-1]) <= trigger <= float(ctx.high[-1])

    def _start(self, ctx: Context, close: Decimal) -> None:
        n = len(self.levels) - 1
        self.start_plan = []
        for k in range(n):
            if self.levels[k + 1] > close:
                self.start_plan.append(k + 1)
            else:
                self._rest(ctx, "BUY", k, self.qty[k])
        if self.start_plan:
            ctx.buy(quote=format(self.quote_per_grid * len(self.start_plan), "f"))
            self.phase = "start_sent"
        else:
            self.phase = "running"

    def _queue_start_sells(self, ctx: Context, fill: dict) -> None:
        self.phase = "running"
        net = self._net_base(ctx, fill)
        share = _floor(net / len(self.start_plan), ctx.symbol.step)
        for level in self.start_plan:
            self.queued.append(("SELL", level, share))

    def _net_base(self, ctx: Context, fill: dict) -> Decimal:
        qty = Decimal(str(fill["qty"]))
        if fill["commission_asset"] == ctx.symbol.base:
            qty -= Decimal(str(fill["commission"]))
        return _floor(qty, ctx.symbol.step)

    def _rest(self, ctx: Context, side: str, level: int, qty) -> None:
        price = self.levels[level]
        if qty <= 0:
            return
        if side == "BUY":
            ctx.buy(quantity=format(Decimal(str(qty)), "f"), price=format(price, "f"))
        else:
            ctx.sell(quantity=format(Decimal(str(qty)), "f"), price=format(price, "f"))
        self.pending[(side, _key(price))] = (level, side)

    def _exit_hit(self, ctx: Context) -> bool:
        p = self.p
        if p.take_profit is not None and float(ctx.high[-1]) >= p.take_profit:
            return True
        return p.stop_loss is not None and float(ctx.low[-1]) <= p.stop_loss

    def _stop(self, ctx: Context) -> None:
        ctx.cancel_all()
        held = _floor(Decimal(str(ctx.position_free)), ctx.symbol.step)
        if self.p.sell_base_on_stop and held > 0:
            ctx.sell(quantity=format(held, "f"))
        self.phase = "stopped"
'''


def grid_params(raw: dict[str, object]) -> dict[str, object]:
    """Validated settings in the form the sandbox takes."""
    return strategy_params(GRID, validate_bot_params(GRID, raw))
