"""Decision outcomes, hit rules, calibration, the session's curve metrics and the warnings (F34).

Pure: no I/O. Percentages are Decimal percent (0.5 means 0.5%). The curve metrics reuse the F07
functions; the sign test lives in F12's significance module.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from statistics import stdev

from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.metrics import risk
from papertrading.domain.metrics.report import time_in_market
from papertrading.domain.metrics.returns import cagr_pct, pct_change, period_returns
from papertrading.domain.metrics.round_trips import Assets, RoundTrip, build_round_trips
from papertrading.domain.metrics.significance import sign_test_p_value
from papertrading.domain.metrics.trades import trade_stats
from papertrading.domain.models import Fill, Side

ZERO = Decimal(0)
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
HORIZON_1H_MS = HOUR_MS
HORIZON_4H_MS = 4 * HOUR_MS
FLAT_BAND_PCT = Decimal("0.5")
MIN_SCORED = 30
MIN_DAYS = 3.0
DAYS_PER_YEAR = 365.0
LOW_CONFIDENCE = Decimal("0.5")
HIGH_CONFIDENCE = Decimal("0.75")
BUCKETS = ("below_0.5", "0.5_to_0.75", "above_0.75")
MISSING_BITS: Mapping[str, int] = {"move_1h": 1, "move_4h": 2, "pnl": 4}

TRADE_DIRECTION: Mapping[str, int] = {"buy": 1, "sell": -1, "hold": 0}
SUPERVISE_DIRECTION: Mapping[str, int] = {
    "start": 1,
    "switch": 1,
    "stop": -1,
    "retune": 0,
    "hold": 0,
}


@dataclass(frozen=True, slots=True)
class Outcome:
    """What is known about one decision. A value is None until it is due and computable."""

    pnl: Decimal | None = None
    move_1h: Decimal | None = None
    move_4h: Decimal | None = None
    direction: int | None = None
    hit_1h: bool | None = None
    hit_4h: bool | None = None
    final: bool = False  # every value is settled: computed, or missing for good
    missing: frozenset[str] = frozenset()  # names of the values whose candles were absent


@dataclass(frozen=True, slots=True)
class Rate:
    hits: int
    count: int
    pct: float | None


@dataclass(frozen=True, slots=True)
class CurveMetrics:
    days: float
    total_return_pct: float | None
    max_drawdown_pct: float | None
    sharpe: float | None
    sortino: float | None
    calmar: float | None
    win_rate_pct: float | None
    profit_factor: float | None
    exposure_pct: float | None


def floor_to(when: int, step: int) -> int:
    return when - when % step


def move_pct(base: Decimal, target: Decimal) -> Decimal:
    """Close-to-close move in percent. The caller guarantees base is positive."""
    return (target / base - 1) * 100


def direction_of(action: str, kind: str, placed_net: Decimal, cancelled: Sequence[Side]) -> int:
    """+1 for a bet up, -1 for a bet down, 0 for no call (scored with the flat band).

    `placed_net` is the signed base quantity of the orders placed (buy +, sell -), used by
    `adjust`. `cancelled` are the sides of the orders cancelled, used by `cancel`: cancelling a
    buy is a bet down, cancelling a sell a bet up.
    """
    if action == "cancel":
        net = sum(-1 if side is Side.BUY else 1 for side in cancelled)
        return (net > 0) - (net < 0)
    if action == "adjust":
        return (placed_net > 0) - (placed_net < 0)
    table = SUPERVISE_DIRECTION if kind == "supervise" else TRADE_DIRECTION
    return table.get(action, 0)


def hit(direction: int, move: Decimal) -> bool:
    """A directional call is right when the move follows it; no call is right when the market
    stays inside the flat band."""
    if direction == 0:
        return abs(move) < FLAT_BAND_PCT
    return direction * move > 0


def fills_pnl(fills: Sequence[Fill], base: str, quote: str, mark: Decimal) -> Decimal:
    """Realised cash plus the position the fills changed, marked at `mark`.

    A buy spends its quote quantity and adds its base quantity; a sell does the reverse. A
    commission in the base asset comes off the base quantity, one in the quote asset off the
    cash. Other commission assets are not valued here.
    """
    cash = ZERO
    held = ZERO
    for fill in fills:
        sign = 1 if fill.side is Side.BUY else -1
        held += sign * fill.qty
        cash -= sign * fill.quote_qty
        if fill.commission_asset == base:
            held -= fill.commission
        elif fill.commission_asset == quote:
            cash -= fill.commission
    return cash + held * mark


def bucket_of(confidence: Decimal) -> str:
    if confidence < LOW_CONFIDENCE:
        return BUCKETS[0]
    if confidence <= HIGH_CONFIDENCE:
        return BUCKETS[1]
    return BUCKETS[2]


def rate_of(flags: Sequence[bool]) -> Rate:
    hits = sum(1 for flag in flags if flag)
    count = len(flags)
    return Rate(hits, count, None if count == 0 else hits / count * 100.0)


def buy_and_hold(
    budget: Decimal, taker_fees: Sequence[Decimal], pairs: Sequence[tuple[Decimal, Decimal]]
) -> Decimal:
    """Final value of buying each symbol with an equal share of the budget at the first close and
    selling at the last. The buy and the sell each pay the taker fee in quote:
    final = sum(budget / n * (1 - fee)^2 * last / first)."""
    count = len(pairs)
    total = ZERO
    for fee, (first, last) in zip(taker_fees, pairs, strict=True):
        total += budget / count * (1 - fee) ** 2 * last / first
    return total


def curve_metrics(
    points: Sequence[EquityPoint],
    fills: Sequence[Fill],
    start_value: Decimal,
    step_ms: int,
    assets: Mapping[str, Assets],
) -> CurveMetrics:
    """The F07 metrics of a forward equity curve. Round trips and exposure are per symbol."""
    if len(points) < 2:
        return CurveMetrics(0.0, None, None, None, None, None, None, None, None)
    times = [p.time for p in points]
    values = [float(p.equity) for p in points]
    returns = period_returns(values)
    per_year = DAYS_PER_YEAR * DAY_MS / step_ms
    initial = float(start_value)
    annual = cagr_pct(initial, values[-1], times[0], times[-1], DAYS_PER_YEAR)
    drawdown = risk.max_drawdown(times, values)
    max_dd = None if drawdown is None else drawdown.max_pct
    closed: list[RoundTrip] = []
    exposures: list[float] = []
    for symbol, pair in assets.items():
        own = [f for f in fills if f.symbol == symbol]
        trips: list[RoundTrip]
        trips, _ = build_round_trips(own, times, None, pair, 0.0)
        closed.extend(trips)
        share = time_in_market(own, times, pair)
        if share is not None:
            exposures.append(share)
    stats = trade_stats(closed)
    return CurveMetrics(
        days=(times[-1] - times[0]) / DAY_MS,
        total_return_pct=pct_change(initial, values[-1]),
        max_drawdown_pct=max_dd,
        sharpe=risk.sharpe(returns, 0.0, per_year),
        sortino=risk.sortino(returns, 0.0, per_year),
        calmar=risk.calmar(annual, max_dd),
        win_rate_pct=stats.win_rate_pct,
        profit_factor=stats.profit_factor,
        exposure_pct=None if not exposures else sum(exposures) / len(exposures),
    )


def daily_noise_pct(points: Sequence[EquityPoint]) -> float | None:
    """One standard error of the total return over the curve, from its daily returns: the
    spread of the day-end values times the square root of the number of days (percent)."""
    last_of_day: dict[int, float] = {}
    for point in points:
        last_of_day[point.time // DAY_MS] = float(point.equity)
    daily = period_returns([last_of_day[day] for day in sorted(last_of_day)])
    if len(daily) < 2:
        return None
    return stdev(daily) * math.sqrt(len(daily)) * 100.0


def sign_test(hits: Sequence[bool]) -> float | None:
    return sign_test_p_value(sum(1 for flag in hits if flag), len(hits))


def warnings(
    scored: int | None,
    days: float,
    excess_pct: float | None,
    noise_pct: float | None,
    missing: int,
) -> list[str]:
    """Plain warnings, each with its number. `scored` is None for a run, which has no decisions."""
    found: list[str] = []
    if scored is not None and scored < MIN_SCORED:
        found.append(f"{scored} decisions: too few to tell skill from luck")
    if days < MIN_DAYS:
        found.append(f"{math.floor(days * 10) / 10:.1f} days of forward data: too few to judge")
    if excess_pct is not None and noise_pct is not None and abs(excess_pct) < noise_pct:
        verb = "beats" if excess_pct >= 0 else "trails"
        found.append(
            f"{verb} buy-and-hold by {abs(excess_pct):.2f}%, inside the noise "
            f"(one standard error is {noise_pct:.2f}%)"
        )
    if missing:
        found.append(f"{missing} decision outcome(s) have missing candles")
    return found
