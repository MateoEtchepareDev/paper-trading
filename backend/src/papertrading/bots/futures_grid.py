"""Futures Grid (F26 phase B2): the preview numbers and the strategy source the sandbox runs.

Model (Binance Futures Grid, as far as the settings go; one-way mode):
- N grids give N + 1 levels (0..N). Each level takes an equal share of the investment as margin,
  investment / (N + 1), so every resting order fits in the margin even at its upper price. Pair k
  (between level k and k + 1) has the base quantity floor(share x leverage / level_{k+1}, step).
- Each level has one resting order: a BUY below the price at levels 0..N-1, a SELL above it at
  levels 1..N. A BUY at level k is answered by a SELL at k + 1 of the same quantity, and a SELL
  at level k + 1 by a BUY at k. That pair is one grid, and its profit is the price gap times the
  quantity, less fees.
- A fill that opens exposure rests its answer as reduce-only; a fill that closes exposure rests an
  opening order. So a long grid, a short grid and a neutral grid use the same rules.
- Long starts with a market buy that covers the sells above the price, and short with a market
  sell that covers the buys below. Neutral starts flat.
- Crossing an upper or lower stop price stops the bot: its orders are cancelled, and with on_stop
  "close" its position is closed by a reduce-only market order.
- The initial margin is the investment. A liquidation stops the run (the engine and the live run
  check it), so the strategy does not see it.
"""

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from papertrading.bots.grid import grid_levels
from papertrading.bots.params import FUTURES_GRID, validate_bot_params
from papertrading.domain.exchange.fees import FeeSchedule

_EIGHT = Decimal("0.00000001")
NEUTRAL = "neutral"
LONG = "long"
SHORT = "short"


@dataclass(frozen=True, slots=True)
class FuturesGridPreview:
    levels: list[Decimal]
    leverage: int
    notional_per_level: Decimal
    margin_per_level: Decimal
    profit_per_grid_gross: Decimal
    profit_per_grid_net: Decimal
    initial_position: Decimal
    initial_margin: Decimal


def _floor(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def pair_quantities(levels: list[Decimal], notional: Decimal, step: Decimal) -> list[Decimal]:
    """The base quantity of each pair k (levels k and k + 1): the notional of one level at the
    pair's upper price, so no order of the pair needs more margin than one level's share."""
    return [_floor(notional / level, step) for level in levels[1:]]


def initial_position(
    direction: str, levels: list[Decimal], quantities: list[Decimal], reference: Decimal
) -> Decimal:
    """The signed size the bot holds right after it starts (a long or a short grid covers the
    orders that would close it). Levels at or below the reference are buys, above it sells."""
    if direction == LONG:
        return sum(
            (quantities[j - 1] for j in range(1, len(levels)) if levels[j] > reference),
            Decimal(0),
        )
    if direction == SHORT:
        return -sum(
            (quantities[j] for j in range(len(levels) - 1) if levels[j] <= reference),
            Decimal(0),
        )
    return Decimal(0)


def futures_grid_preview(
    raw: dict[str, object],
    reference: Decimal,
    step: Decimal = _EIGHT,
    tick: Decimal = _EIGHT,
    fees: FeeSchedule | None = None,
) -> FuturesGridPreview:
    """The levels, the margin and the profit of one grid at the reference price. Profit is
    the price gap of the grid's pair (the pair that holds the reference), less the maker fee on
    both legs. A reference outside the range gives no pair, so the profit is 0."""
    values = validate_bot_params(FUTURES_GRID, raw)
    lower = Decimal(str(values["lower_price"]))
    upper = Decimal(str(values["upper_price"]))
    grids = int(str(values["grids"]))
    leverage = int(str(values["leverage"]))
    investment = Decimal(str(values["investment"]))
    direction = str(values["direction"])
    levels = grid_levels(lower, upper, grids, str(values["mode"]), tick)
    notional = investment * Decimal(leverage) / Decimal(grids + 1)
    quantities = pair_quantities(levels, notional, step)
    rate = (fees or FeeSchedule()).maker
    gross, net = _pair_profit(levels, quantities, reference, rate)
    position = initial_position(direction, levels, quantities, reference)
    return FuturesGridPreview(
        levels=levels,
        leverage=leverage,
        notional_per_level=notional,
        margin_per_level=notional / Decimal(leverage),
        profit_per_grid_gross=gross,
        profit_per_grid_net=net,
        initial_position=position,
        initial_margin=abs(position) * reference / Decimal(leverage),
    )


def _pair_profit(
    levels: list[Decimal], quantities: list[Decimal], reference: Decimal, rate: Decimal
) -> tuple[Decimal, Decimal]:
    for k in range(len(levels) - 1):
        if levels[k] <= reference < levels[k + 1]:
            qty = quantities[k]
            gross = qty * (levels[k + 1] - levels[k])
            fees = qty * (levels[k] + levels[k + 1]) * rate
            return gross, gross - fees
    return Decimal(0), Decimal(0)


FUTURES_GRID_CODE = '''\
"""Futures Grid bot (Binance-style settings). Built into papertrading; do not edit by hand."""

from decimal import ROUND_DOWN, Decimal

from pt_sdk import Context, Strategy


def _floor(value, step):
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _key(price):
    return round(float(price), 8)


class FuturesGridBot(Strategy):
    params = {
        "direction": "neutral",
        "investment": 0.0,
        "leverage": 1,
        "lower_price": 0.0,
        "upper_price": 0.0,
        "grids": 10,
        "mode": "arithmetic",
        "trigger_price": None,
        "upper_stop_price": None,
        "lower_stop_price": None,
        "on_stop": "keep",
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
        self.start_orders = []
        self.net = Decimal(0)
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
        notional = Decimal(str(p.investment)) * Decimal(int(p.leverage)) / Decimal(n + 1)
        self.qty = [_floor(notional / lv, ctx.symbol.step) for lv in self.levels[1:]]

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
        if self._stop_hit(ctx):
            self._stop(ctx)
            return
        if inside and self.queued:
            queued, self.queued = self.queued, []
            for side, level, qty, reduce_only in queued:
                self._rest(ctx, side, level, qty, reduce_only)

    def on_fill(self, ctx: Context, fill: dict) -> None:
        """Track the net size, then queue the answer to a grid fill. Answers are placed in
        on_candle, after the stop check, so a stop cancels them too."""
        self._recover_if_restarted(ctx)
        qty = Decimal(str(fill["qty"]))
        before = self.net
        self.net += qty if fill["side"] == "BUY" else -qty
        opened = abs(self.net) > abs(before)
        if self.phase == "start_sent" and not fill["is_maker"]:
            self.phase = "running"
            self.queued.extend(self.start_orders)
            return
        if self.phase != "running":
            return
        found = self._take_pending(fill)
        if found is None:
            return
        level, order_qty = found
        if fill["side"] == "BUY":
            if level + 1 <= len(self.levels) - 1:
                self.queued.append(("SELL", level + 1, order_qty, opened))
        elif level - 1 >= 0:
            self.queued.append(("BUY", level - 1, order_qty, opened))

    def _recover_if_restarted(self, ctx: Context) -> None:
        """A restarted run has no memory, but the venue still holds its resting orders. In the
        wait phase, with open orders in sight, rebuild the order map and the net size (the
        position before this step's fills), and run on."""
        if self.phase != "wait" or not ctx.open_orders:
            return
        self.phase = "running"
        self.net = Decimal(str(ctx.position))
        for fill in ctx.fills:
            signed = Decimal(str(fill["qty"]))
            self.net -= signed if fill["side"] == "BUY" else -signed
        for order in ctx.open_orders:
            level = self._level_index(float(order["price"]))
            if level is None:
                continue
            remaining = Decimal(str(order["orig_qty"])) - Decimal(str(order["executed_qty"]))
            self.pending[(order["side"], _key(order["price"]))] = (level, remaining)

    def _level_index(self, price: float) -> int | None:
        for index, level in enumerate(self.levels):
            if _key(level) == _key(price):
                return index
        return None

    def _take_pending(self, fill: dict) -> tuple | None:
        """The resting order a fill belongs to: the nearest limit on the far side of the fill
        price (a fill may improve on its limit), as in the spot grid."""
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
        level, qty = self.pending.pop((side, pick))
        return level, qty

    def _triggered(self, ctx: Context) -> bool:
        trigger = self.p.trigger_price
        if trigger is None:
            return True
        return float(ctx.low[-1]) <= trigger <= float(ctx.high[-1])

    def _start(self, ctx: Context, close: Decimal) -> None:
        """Buys at or below the price, sells above it. A long or a short grid first covers the
        orders that would close it with a market order, and rests them once it has filled."""
        n = len(self.levels) - 1
        direction = self.p.direction
        self.start_orders = []
        cover = Decimal(0)
        for j in range(n + 1):
            if self.levels[j] <= close:
                if j < n:
                    self._plan(j, "BUY", self.qty[j], direction == "short")
                    if direction == "short":
                        cover += self.qty[j]
            elif j >= 1:
                self._plan(j, "SELL", self.qty[j - 1], direction == "long")
                if direction == "long":
                    cover += self.qty[j - 1]
        if direction == "neutral":
            for side, level, qty, reduce_only in self.start_orders:
                self._rest(ctx, side, level, qty, reduce_only)
            self.start_orders = []
            self.phase = "running"
            return
        if cover > 0:
            text = format(cover, "f")
            if direction == "long":
                ctx.buy(quantity=text)
            else:
                ctx.sell(quantity=text)
            self.phase = "start_sent"
        else:
            self.phase = "running"

    def _plan(self, level: int, side: str, qty, reduce_only: bool) -> None:
        if qty > 0:
            self.start_orders.append((side, level, qty, reduce_only))

    def _rest(self, ctx: Context, side: str, level: int, qty, reduce_only: bool) -> None:
        price = self.levels[level]
        key = (side, _key(price))
        if qty <= 0 or key in self.pending:
            return
        kwargs = {"quantity": format(Decimal(str(qty)), "f"), "price": format(price, "f")}
        if reduce_only:
            kwargs["reduce_only"] = True
        if side == "BUY":
            ctx.buy(**kwargs)
        else:
            ctx.sell(**kwargs)
        self.pending[key] = (level, Decimal(str(qty)))

    def _stop_hit(self, ctx: Context) -> bool:
        p = self.p
        if p.upper_stop_price is not None and float(ctx.high[-1]) >= p.upper_stop_price:
            return True
        return p.lower_stop_price is not None and float(ctx.low[-1]) <= p.lower_stop_price

    def _stop(self, ctx: Context) -> None:
        ctx.cancel_all()
        self.queued = []
        self.start_orders = []
        held = Decimal(str(ctx.position))
        if self.p.on_stop == "close" and held != 0:
            size = _floor(abs(held), ctx.symbol.step)
            if size > 0:
                text = format(size, "f")
                if held > 0:
                    ctx.sell(quantity=text, reduce_only=True)
                else:
                    ctx.buy(quantity=text, reduce_only=True)
        self.phase = "stopped"
'''
