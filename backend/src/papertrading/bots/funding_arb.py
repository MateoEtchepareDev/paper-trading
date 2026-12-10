"""F28 phase B: the funding rate arbitrage bot's numbers and rules (no I/O).

A spot (or margin) long and a USDⓈ-M futures short of equal size, collecting funding when the
3-day cumulative rate is positive (Positive Carry), and the mirror image when it is negative
(Reverse Carry). The 10% buffer and the notional limits follow the Binance FAQ; the values marked
"to confirm" in the spec are settings with approximate defaults.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.models import Candle

POSITIVE_CARRY = "positive_carry"
REVERSE_CARRY = "reverse_carry"
FUNDING_PERIODS_PER_DAY = 3
THREE_DAY_PERIODS = 3 * FUNDING_PERIODS_PER_DAY
DAYS_PER_YEAR = Decimal(365)
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class FundingArbSettings:
    """The editable values. The defaults are approximate: the Binance FAQ does not state the
    leverage range, the notional minimum multiplier or the fee rates (spec, "to confirm")."""

    buffer_pct: Decimal = Decimal(10)
    leverage: int = 2
    leverage_min: int = 1
    leverage_max: int = 20
    notional_min_multiplier: Decimal = Decimal("2.5")
    notional_cap_fraction: Decimal = Decimal("0.1")
    entry_spread: Decimal = Decimal("-0.001")
    exit_spread: Decimal = Decimal("-0.001")
    spot_taker: Decimal = Decimal("0.001")
    futures_taker: Decimal = Decimal("0.0005")
    maintenance_margin: Decimal = Decimal("0.005")  # to confirm
    first_tier_cap: Decimal = Decimal(40_000_000)  # to confirm
    futures_min_notional: Decimal = Decimal(5)  # to confirm
    spot_min_order: Decimal = Decimal(10)  # to confirm


@dataclass(frozen=True, slots=True)
class Sizing:
    direction: str
    investment: Decimal
    deployed: Decimal
    buffer: Decimal
    quantity: Decimal
    notional: Decimal


def cumulative_rate(rates: Sequence[Decimal]) -> Decimal:
    """The sum of the last 3 days of funding rates (9 periods of 8 hours). Fewer periods give the
    sum of what there is."""
    return sum(rates[-THREE_DAY_PERIODS:], _ZERO)


def direction_of(rate_3d: Decimal) -> str | None:
    """Positive Carry for a positive 3-day rate, Reverse Carry for a negative one, None at zero."""
    if rate_3d > _ZERO:
        return POSITIVE_CARRY
    if rate_3d < _ZERO:
        return REVERSE_CARRY
    return None


def apr(rate_3d: Decimal) -> Decimal:
    """The APR shown by the bot, as a fraction: |3-day rate| / 3 x 365 (0.0009 gives 0.1095)."""
    return abs(rate_3d) / Decimal(3) * DAYS_PER_YEAR


def floor_to(value: Decimal, step: Decimal) -> Decimal:
    if step <= _ZERO:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def size_position(
    direction: str,
    investment: Decimal,
    price: Decimal,
    step: Decimal,
    buffer_pct: Decimal = Decimal(10),
) -> Sizing:
    """The buffer is held back from the investment; the rest is deployed as the spot quantity,
    and the futures short is the same quantity."""
    buffer = investment * buffer_pct / _HUNDRED
    deployed = investment - buffer
    quantity = floor_to(deployed / price, step)
    return Sizing(
        direction=direction,
        investment=investment,
        deployed=deployed,
        buffer=buffer,
        quantity=quantity,
        notional=quantity * price,
    )


def notional_limits(
    first_tier_cap: Decimal,
    futures_min_notional: Decimal,
    spot_min_order: Decimal,
    settings: FundingArbSettings,
) -> tuple[Decimal, Decimal]:
    """The (minimum, maximum) notional of one strategy: the maximum is the first-tier cap times
    the cap fraction; the minimum is the multiplier times the greater of the two minimums."""
    minimum = settings.notional_min_multiplier * max(futures_min_notional, spot_min_order)
    return minimum, first_tier_cap * settings.notional_cap_fraction


def deployed_of(investment: Decimal, buffer_pct: Decimal) -> Decimal:
    """The USDT deployed into the hedge: the investment less the buffer held back."""
    return investment - investment * buffer_pct / _HUNDRED


def bounds_of(settings: FundingArbSettings) -> tuple[Decimal, Decimal]:
    """The (minimum, maximum) deployed USDT that the settings allow."""
    return notional_limits(
        settings.first_tier_cap,
        settings.futures_min_notional,
        settings.spot_min_order,
        settings,
    )


def spread_of(direction: str, spot: Decimal, futures: Decimal) -> Decimal:
    """Positive Carry: (futures - spot) / spot. Reverse Carry: (spot - futures) / futures."""
    if direction == POSITIVE_CARRY:
        return (futures - spot) / spot
    return (spot - futures) / futures


def entry_open(direction: str, spot: Decimal, futures: Decimal, target: Decimal) -> bool:
    """The position opens when the spread reaches the target (a target of -0.001 accepts -0.1%)."""
    return spread_of(direction, spot, futures) >= target


def funding_per_period(signed_futures_notional: Decimal, rate: Decimal) -> Decimal:
    """Funding received by the futures leg in one period. A long pays a positive rate and a short
    receives it, so a short (negative signed notional) with a positive rate is credited."""
    return -signed_futures_notional * rate


def round_trip_fees(notional: Decimal, settings: FundingArbSettings) -> Decimal:
    """Fees of one open and one close: both legs, taker rates, two fills each."""
    return notional * (settings.spot_taker + settings.futures_taker) * Decimal(2)


def breakeven_periods(fees: Decimal, funding_each_period: Decimal) -> Decimal | None:
    """The funding periods needed to pay the round-trip fees; None when no funding is earned."""
    if funding_each_period <= _ZERO:
        return None
    return fees / funding_each_period


@dataclass(frozen=True, slots=True)
class FundingArbNumbers:
    funding_collected: Decimal
    basis_pnl: Decimal
    fees: Decimal
    net: Decimal
    apr: Decimal
    runtime_ms: int


def bot_numbers(
    *,
    funding_collected: Decimal,
    spot_pnl: Decimal,
    futures_pnl: Decimal,
    fees: Decimal,
    rate_3d: Decimal,
    runtime_ms: int,
) -> FundingArbNumbers:
    """The bot numbers: funding collected, the basis P&L (both legs' price moves, which cancel
    when the hedge holds), the fees, the net, the APR and the runtime."""
    basis = spot_pnl + futures_pnl
    return FundingArbNumbers(
        funding_collected=funding_collected,
        basis_pnl=basis,
        fees=fees,
        net=funding_collected + basis - fees,
        apr=apr(rate_3d),
        runtime_ms=runtime_ms,
    )


def delta_neutral_pnl(
    quantity: Decimal, start_price: Decimal, end_price: Decimal
) -> tuple[Decimal, Decimal]:
    """(spot P&L, futures P&L) of a long spot and a short futures of the same quantity."""
    move = end_price - start_price
    return quantity * move, -quantity * move


@dataclass(frozen=True, slots=True)
class Step:
    """One aligned point of a two-leg run: the spot last price, the futures mark, and the funding
    rate settled here (None when no funding period ends at this point)."""

    spot: Decimal
    mark: Decimal
    funding_rate: Decimal | None = None


@dataclass(frozen=True, slots=True)
class SimResult:
    state: str  # "no_trade", "waiting", "open", "stopped" or "liquidated"
    cash: Decimal
    spot_qty: Decimal
    short_qty: Decimal
    liquidation_price: Decimal
    numbers: FundingArbNumbers | None
    equity: Decimal
    periods: int
    events: tuple[str, ...]


@dataclass(slots=True)
class _Book:
    cash: Decimal
    spot_qty: Decimal = _ZERO
    short_qty: Decimal = _ZERO
    entry: Decimal = _ZERO
    cost: Decimal = _ZERO
    spot_sold: Decimal = _ZERO
    futures_realised: Decimal = _ZERO
    funding: Decimal = _ZERO
    fees: Decimal = _ZERO


def liquidation_price(entry: Decimal, settings: FundingArbSettings) -> Decimal:
    """The price at which a short opened at `entry` is liquidated: the margin is entry / leverage
    and the maintenance share of it is kept back, so the price moves up by (1 - mmr) / leverage."""
    return entry * (1 + (1 - settings.maintenance_margin) / Decimal(settings.leverage))


def _open_legs(
    book: _Book, step: Step, investment: Decimal, lot_step: Decimal, settings: FundingArbSettings
) -> None:
    sizing = size_position(POSITIVE_CARRY, investment, step.spot, lot_step, settings.buffer_pct)
    qty = sizing.quantity
    book.spot_qty = book.short_qty = qty
    book.entry = step.mark
    book.cost = qty * step.spot
    fee = book.cost * settings.spot_taker + qty * step.mark * settings.futures_taker
    book.cash -= book.cost + fee
    book.fees += fee


def _settle_funding(book: _Book, step: Step, rate: Decimal) -> None:
    paid = funding_per_period(-book.short_qty * step.mark, rate)
    book.cash += paid
    book.funding += paid


def _close_short(book: _Book, price: Decimal, fee_rate: Decimal) -> None:
    pnl = (book.entry - price) * book.short_qty
    fee = book.short_qty * price * fee_rate
    book.futures_realised += pnl
    book.cash += pnl - fee
    book.fees += fee
    book.short_qty = _ZERO


def _sell_spot(book: _Book, price: Decimal, settings: FundingArbSettings) -> None:
    proceeds = book.spot_qty * price
    fee = proceeds * settings.spot_taker
    book.spot_sold += proceeds
    book.cash += proceeds - fee
    book.fees += fee
    book.spot_qty = _ZERO


def _numbers(
    book: _Book, last: Step, periods: int, rate_3d: Decimal, step_ms: int
) -> FundingArbNumbers:
    spot_pnl = book.spot_sold + book.spot_qty * last.spot - book.cost
    futures_pnl = book.futures_realised + (book.entry - last.mark) * book.short_qty
    return bot_numbers(
        funding_collected=book.funding,
        spot_pnl=spot_pnl,
        futures_pnl=futures_pnl,
        fees=book.fees,
        rate_3d=rate_3d,
        runtime_ms=periods * step_ms,
    )


def simulate_hedge(
    steps: Sequence[Step],
    history_rates: Sequence[Decimal],
    investment: Decimal,
    settings: FundingArbSettings,
    *,
    lot_step: Decimal,
    stop_at: int | None = None,
    step_ms: int = 0,
) -> SimResult:
    """Positive Carry only. Opens the spot long and the futures short at the first step where the
    entry spread is reached, settles funding on each step that carries a rate, and closes both
    legs at `stop_at` or when the mark reaches the liquidation price (the bot then stops).
    The futures margin is not taken from the investment: the leverage only sets the liquidation
    price. Reverse Carry needs spot holdings and is not run here (state "no_trade")."""
    rate_3d = cumulative_rate(history_rates)
    if direction_of(rate_3d) != POSITIVE_CARRY:
        return SimResult("no_trade", investment, _ZERO, _ZERO, _ZERO, None, investment, 0, ())
    book = _Book(cash=investment)
    liq = _ZERO
    state, periods, events = "waiting", 0, []
    last: Step | None = None
    for index, step in enumerate(steps):
        last = step
        if state == "waiting":
            if entry_open(POSITIVE_CARRY, step.spot, step.mark, settings.entry_spread):
                _open_legs(book, step, investment, lot_step, settings)
                liq = liquidation_price(step.mark, settings)
                state = "open"
                events.append(f"{index}:open")
            continue
        if step.funding_rate is not None:
            _settle_funding(book, step, step.funding_rate)
            periods += 1
            events.append(f"{index}:funding")
        if step.mark >= liq:
            _close_short(book, liq, _ZERO)
            _sell_spot(book, step.spot, settings)
            state = "liquidated"
            events.append(f"{index}:liquidated")
            break
        if index == stop_at:
            _close_short(book, step.mark, settings.futures_taker)
            _sell_spot(book, step.spot, settings)
            state = "stopped"
            events.append(f"{index}:stopped")
            break
    if last is None or state == "waiting":
        return SimResult(state, book.cash, _ZERO, _ZERO, _ZERO, None, investment, 0, tuple(events))
    numbers = _numbers(book, last, periods, rate_3d, step_ms)
    equity = book.cash + book.spot_qty * last.spot + (book.entry - last.mark) * book.short_qty
    return SimResult(
        state=state,
        cash=book.cash,
        spot_qty=book.spot_qty,
        short_qty=book.short_qty,
        liquidation_price=liq,
        numbers=numbers,
        equity=equity,
        periods=periods,
        events=tuple(events),
    )


def build_steps(
    spot: Sequence[Candle],
    marks: Mapping[int, Candle],
    funding: Sequence[FundingPoint],
    step_ms: int,
) -> list[Step]:
    """Align the spot candles with the mark candle of the same time (candles without a mark are
    skipped). A funding point applies to the candle whose time bucket contains it."""
    rates: dict[int, Decimal] = {}
    for point in funding:
        rates[(point.time // step_ms) * step_ms] = point.rate
    steps: list[Step] = []
    for candle in spot:
        mark = marks.get(candle.t)
        if mark is None:
            continue
        steps.append(
            Step(
                spot=Decimal(str(candle.c)),
                mark=Decimal(str(mark.c)),
                funding_rate=rates.get(candle.t),
            )
        )
    return steps


def history_rates(funding: Sequence[FundingPoint], start: int) -> list[Decimal]:
    """The funding rates before `start`, oldest first: the 3-day rate is taken from their end."""
    return [point.rate for point in sorted(funding, key=lambda p: p.time) if point.time < start]


__all__ = [
    "POSITIVE_CARRY",
    "REVERSE_CARRY",
    "FundingArbNumbers",
    "FundingArbSettings",
    "SimResult",
    "Sizing",
    "Step",
    "apr",
    "bot_numbers",
    "bounds_of",
    "breakeven_periods",
    "build_steps",
    "cumulative_rate",
    "delta_neutral_pnl",
    "deployed_of",
    "direction_of",
    "entry_open",
    "floor_to",
    "funding_per_period",
    "history_rates",
    "liquidation_price",
    "notional_limits",
    "round_trip_fees",
    "simulate_hedge",
    "size_position",
    "spread_of",
]
