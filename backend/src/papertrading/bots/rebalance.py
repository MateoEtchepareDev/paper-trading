"""Rebalancing (F21): the planner, the wake schedule and the multi-symbol backtest simulator.

Binance-style settings (see params.py): 2 to 10 coins with target percentages of the portfolio
value, a drift threshold, and a time interval.

- The planner is pure. It compares each coin's share of the portfolio value (cash included in
  the total) with its target. When the largest drift is above the threshold it returns orders:
  sells first (floored to the lot size, capped at the held quantity), then buys funded from the
  cash left after the sells. Sells receive cash less the taker fee. A buy is funded at its IOC
  limit (1% above the price), so the wallet can lock it; the buy fee is taken in base, as on the
  engine.
- The schedule maps the trigger and interval to a wake timeframe the session already supports and
  a counter: a 3d..28d interval is every n wakes on 1d; 30m, 8h and 12h use 15m or 4h wakes.
- The simulator drives the same Account and Wallet as the engine, with candles of every symbol
  aligned by time. Decisions happen on the wake counter, each order is an IOC limit whose fill is
  the candle close with the taker fee and the lot rules of the account, and the result reports P&L
  against buying the initial allocation at the first close and holding it.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal

from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    Candle,
    Fill,
    OrderRequest,
    OrderType,
    Side,
    TimeInForce,
)

HUNDRED = Decimal(100)
ZERO = Decimal(0)
IOC_BAND = Decimal("0.01")  # an IOC limit sits 1% through the reference price
TRIGGER_THRESHOLD = "threshold"
TRIGGER_TIME = "time"
THRESHOLD_TIMEFRAME = "1h"
_INTERVAL_WAKES: dict[str, tuple[str, int]] = {
    "30m": ("15m", 2),
    "1h": ("1h", 1),
    "4h": ("4h", 1),
    "8h": ("4h", 2),
    "12h": ("4h", 3),
    "1d": ("1d", 1),
    "3d": ("1d", 3),
    "7d": ("1d", 7),
    "14d": ("1d", 14),
    "28d": ("1d", 28),
}


def wake_schedule(trigger: str, interval: str) -> tuple[str, int]:
    """The wake timeframe and the number of wakes between two decisions."""
    if trigger == TRIGGER_TIME:
        return _INTERVAL_WAKES[interval]
    return THRESHOLD_TIMEFRAME, 1


def is_decision_wake(index: int, every: int) -> bool:
    """Wake `index` (counted from 0) is a decision when it is a multiple of `every`."""
    return index % every == 0


@dataclass(frozen=True, slots=True)
class PlannedOrder:
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal


@dataclass(frozen=True, slots=True)
class Plan:
    triggered: bool
    reason: str
    orders: tuple[PlannedOrder, ...]
    value: Decimal
    worst: str  # the coin with the largest drift, "" when the value is zero


def portfolio_value(
    cash: Decimal, holdings: Mapping[str, Decimal], prices: Mapping[str, Decimal]
) -> Decimal:
    return cash + sum((qty * prices[s] for s, qty in holdings.items()), ZERO)


def _floor_qty(raw: Decimal, info: SymbolInfo, price: Decimal) -> Decimal:
    """Floor to the lot step; below the minimum quantity or notional the order is dropped (0)."""
    if raw <= ZERO:
        return ZERO
    lot = info.lot_size
    qty = (raw / lot.step_size).to_integral_value(rounding=ROUND_FLOOR) * lot.step_size
    if qty < lot.min_qty or qty <= ZERO:
        return ZERO
    if info.notional is not None and qty * price < info.notional.min_notional:
        return ZERO
    return qty


def plan_rebalance(
    targets: Mapping[str, Decimal],
    holdings: Mapping[str, Decimal],
    prices: Mapping[str, Decimal],
    infos: Mapping[str, SymbolInfo],
    cash: Decimal,
    threshold: Decimal,
    fee_rate: Decimal,
    force: bool = False,
) -> Plan:
    """The orders that bring the coins back to their targets, or no orders when no drift is
    above the threshold. `force` rebalances regardless (the initial allocation)."""
    values = {s: holdings.get(s, ZERO) * prices[s] for s in targets}
    value = cash + sum(values.values(), ZERO)
    if value <= ZERO:
        return Plan(False, "no value to rebalance", (), value, "")
    drift = {s: values[s] / value * HUNDRED - targets[s] for s in targets}
    worst = max(targets, key=lambda s: abs(drift[s]))
    summary = f"{worst} {_pct(values[worst] / value * HUNDRED)}% vs target {targets[worst]}%"
    if not force and abs(drift[worst]) <= threshold:
        reason = f"{summary}; no drift above the {threshold}% threshold, hold"
        return Plan(False, reason, (), value, worst)
    reason = "initial allocation" if force else f"{summary} > {threshold}% threshold"
    sells: list[PlannedOrder] = []
    for s in targets:
        delta = value * targets[s] / HUNDRED - values[s]
        if delta >= ZERO:
            continue
        qty = _floor_qty(min(-delta / prices[s], holdings.get(s, ZERO)), infos[s], prices[s])
        if qty > ZERO:
            sells.append(PlannedOrder(s, Side.SELL, qty, prices[s]))
            cash += qty * prices[s] * (1 - fee_rate)
    buys: list[PlannedOrder] = []
    for s in targets:
        delta = value * targets[s] / HUNDRED - values[s]
        if delta <= ZERO or cash <= ZERO:
            continue
        limit = prices[s] * (1 + IOC_BAND)
        qty = _floor_qty(min(delta / prices[s], cash / limit), infos[s], prices[s])
        if qty > ZERO:
            buys.append(PlannedOrder(s, Side.BUY, qty, prices[s]))
            cash -= qty * limit
    orders = tuple(sells + buys)
    if not orders:
        reason = f"{reason}; nothing tradable at the lot size"
    return Plan(True, reason, orders, value, worst)


def _pct(value: Decimal) -> str:
    return f"{value:.1f}"


def ioc_request(order: PlannedOrder) -> OrderRequest:
    """An IOC limit through the reference price: a market order in effect."""
    band = Decimal(1) + IOC_BAND if order.side is Side.BUY else Decimal(1) - IOC_BAND
    return OrderRequest(
        symbol=order.symbol,
        side=order.side,
        type=OrderType.LIMIT,
        quantity=order.quantity,
        price=order.price * band,
        time_in_force=TimeInForce.IOC,
    )


@dataclass(frozen=True, slots=True)
class Aligned:
    time: int
    closes: Mapping[str, Candle]


def align(series: Mapping[str, Sequence[Candle]]) -> list[Aligned]:
    """The candle times every symbol has, in order, with each symbol's candle at that time."""
    if not series:
        return []
    by_time = [{c.t: c for c in candles} for candles in series.values()]
    common = sorted(set.intersection(*(set(m) for m in by_time)))
    return [Aligned(t, {s: m[t] for s, m in zip(series, by_time, strict=True)}) for t in common]


@dataclass(frozen=True, slots=True)
class Decision:
    time: int
    triggered: bool
    reason: str
    orders: tuple[PlannedOrder, ...]


@dataclass(frozen=True, slots=True)
class SimSettings:
    targets: Mapping[str, Decimal]
    threshold: Decimal
    every: int
    investment: Decimal
    quote: str
    fees: FeeSchedule = field(default_factory=FeeSchedule)


@dataclass(frozen=True, slots=True)
class SimResult:
    fills: list[Fill]
    decisions: list[Decision]
    equity_curve: list[EquityPoint]
    final_value: Decimal
    hold_value: Decimal
    hold_curve: list[EquityPoint]  # the initial allocation held, valued at every close
    pnl: Decimal
    pnl_vs_hold: Decimal
    rebalances: int  # triggered decisions after the initial allocation


def _prices(aligned: Aligned) -> dict[str, Decimal]:
    return {s: Decimal(str(c.c)) for s, c in aligned.closes.items()}


def simulate(
    series: Mapping[str, Sequence[Candle]],
    infos: Mapping[str, SymbolInfo],
    settings: SimSettings,
) -> SimResult:
    """Run the rebalance rules on aligned candles. Fills at each close, with the account rules."""
    rows = align(series)
    if not rows:
        raise ValueError("no common candles for the symbols")
    wallet = Wallet({settings.quote: settings.investment})
    account = Account(wallet, infos, settings.fees)
    fees = settings.fees
    decisions: list[Decision] = []
    curve: list[EquityPoint] = []
    for index, row in enumerate(rows):
        prices = _prices(row)
        if is_decision_wake(index, settings.every):
            holdings = {s: wallet.balance(infos[s].base_asset).total for s in settings.targets}
            plan = plan_rebalance(
                settings.targets,
                holdings,
                prices,
                infos,
                wallet.balance(settings.quote).free,
                settings.threshold,
                fees.taker,
                force=all(qty == ZERO for qty in holdings.values()),
            )
            for order in plan.orders:
                placed = account.place(ioc_request(order), order.price, row.time)
                account.apply_fill(placed.order_id, order.price, order.quantity, False, row.time)
            decisions.append(Decision(row.time, plan.triggered, plan.reason, plan.orders))
        curve.append(EquityPoint(row.time, _value(wallet, infos, settings, prices)))
    final = curve[-1].equity
    hold = hold_curve(series, infos, settings)
    rebalances = sum(1 for d in decisions[1:] if d.triggered and d.orders)
    return SimResult(
        fills=account.fills(),
        decisions=decisions,
        equity_curve=curve,
        final_value=final,
        hold_value=hold[-1].equity,
        hold_curve=hold,
        pnl=final - settings.investment,
        pnl_vs_hold=final - hold[-1].equity,
        rebalances=rebalances,
    )


def _value(
    wallet: Wallet,
    infos: Mapping[str, SymbolInfo],
    settings: SimSettings,
    prices: Mapping[str, Decimal],
) -> Decimal:
    value = wallet.balance(settings.quote).total
    for s in settings.targets:
        value += wallet.balance(infos[s].base_asset).total * prices[s]
    return value


def hold_curve(
    series: Mapping[str, Sequence[Candle]],
    infos: Mapping[str, SymbolInfo],
    settings: SimSettings,
) -> list[EquityPoint]:
    """The initial allocation bought at the first close, valued at every close. Its last point is
    the buy and hold of the whole allocation, the benchmark of the rebalance."""
    rows = align(series)
    wallet = Wallet({settings.quote: settings.investment})
    account = Account(wallet, infos, settings.fees)
    first = _prices(rows[0])
    holdings = {s: ZERO for s in settings.targets}
    plan = plan_rebalance(
        settings.targets,
        holdings,
        first,
        infos,
        settings.investment,
        settings.threshold,
        settings.fees.taker,
        force=True,
    )
    for order in plan.orders:
        placed = account.place(ioc_request(order), order.price, rows[0].time)
        account.apply_fill(placed.order_id, order.price, order.quantity, False, rows[0].time)
    return [EquityPoint(row.time, _value(wallet, infos, settings, _prices(row))) for row in rows]


def hold_value(
    series: Mapping[str, Sequence[Candle]],
    infos: Mapping[str, SymbolInfo],
    settings: SimSettings,
) -> Decimal:
    """The initial allocation bought at the first close and held to the last close."""
    return hold_curve(series, infos, settings)[-1].equity


def held_value(
    setup: "Setup",
    infos: Mapping[str, SymbolInfo],
    fees: Mapping[str, FeeSchedule],
    start: Mapping[str, Decimal],
    now: Mapping[str, Decimal],
    at: int,
) -> Decimal:
    """The initial allocation bought at the start prices, valued at `now`: the buy and hold that a
    live session is measured against. The same orders and account rules as `hold_curve`, with the
    session's own fees."""
    wallet = Wallet({setup.quote: setup.investment})
    account = Account(wallet, infos, fees)
    plan = plan_rebalance(
        setup.targets,
        {s: ZERO for s in setup.targets},
        start,
        infos,
        setup.investment,
        setup.threshold,
        fees[setup.symbols[0]].taker,
        force=True,
    )
    for order in plan.orders:
        placed = account.place(ioc_request(order), order.price, at)
        account.apply_fill(placed.order_id, order.price, order.quantity, False, at)
    value = wallet.balance(setup.quote).total
    for s in setup.targets:
        value += wallet.balance(infos[s].base_asset).total * now[s]
    return value


@dataclass(frozen=True, slots=True)
class Setup:
    """The rebalance settings of one session, as the session stores them."""

    quote: str
    investment: Decimal
    targets: Mapping[str, Decimal]  # symbol -> target percent
    threshold: Decimal
    trigger: str
    interval: str
    timeframe: str
    every: int
    stop_loss_pct: Decimal | None
    take_profit_pct: Decimal | None
    sell_all: bool

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(self.targets)


def setup_from_params(values: Mapping[str, object]) -> Setup:
    """The setup from validated bot parameters (see params.validate_bot_params)."""
    quote = str(values["quote"])
    targets = {f"{coin}{quote}": pct for coin, pct in _coins(values["coins"])}
    trigger = str(values["trigger_type"])
    interval = str(values["interval"])
    timeframe, every = wake_schedule(trigger, interval)
    return Setup(
        quote=quote,
        investment=Decimal(str(values["investment"])),
        targets=targets,
        threshold=Decimal(str(values["threshold"])),
        trigger=trigger,
        interval=interval,
        timeframe=timeframe,
        every=every,
        stop_loss_pct=_optional(values.get("stop_loss")),
        take_profit_pct=_optional(values.get("take_profit")),
        sell_all=bool(values.get("sell_all_on_stop", False)),
    )


def _coins(raw: object) -> list[tuple[str, Decimal]]:
    if not isinstance(raw, list):
        raise TypeError("coins must be validated first")
    return [(str(coin), Decimal(str(pct))) for coin, pct in raw]  # pyright: ignore[reportUnknownVariableType]


def _optional(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def setup_to_json(setup: Setup) -> dict[str, object]:
    return {
        "quote": setup.quote,
        "investment": str(setup.investment),
        "targets": [[s, str(p)] for s, p in setup.targets.items()],  # keeps the order
        "threshold": str(setup.threshold),
        "trigger": setup.trigger,
        "interval": setup.interval,
        "timeframe": setup.timeframe,
        "every": setup.every,
        "stop_loss_pct": None if setup.stop_loss_pct is None else str(setup.stop_loss_pct),
        "take_profit_pct": None if setup.take_profit_pct is None else str(setup.take_profit_pct),
        "sell_all": setup.sell_all,
    }


def setup_from_json(raw: Mapping[str, object]) -> Setup:
    pairs: list[list[str]] = raw["targets"]  # type: ignore[assignment]
    return Setup(
        quote=str(raw["quote"]),
        investment=Decimal(str(raw["investment"])),
        targets={str(s): Decimal(str(p)) for s, p in pairs},
        threshold=Decimal(str(raw["threshold"])),
        trigger=str(raw["trigger"]),
        interval=str(raw["interval"]),
        timeframe=str(raw["timeframe"]),
        every=int(str(raw["every"])),
        stop_loss_pct=_optional(raw["stop_loss_pct"]),
        take_profit_pct=_optional(raw["take_profit_pct"]),
        sell_all=bool(raw["sell_all"]),
    )
