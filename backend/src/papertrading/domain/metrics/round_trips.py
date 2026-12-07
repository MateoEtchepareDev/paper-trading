from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from papertrading.domain.models import Fill, Side

POSITION_EPS = 1e-9
BNB = "BNB"


@dataclass(frozen=True)
class RoundTrip:
    direction: Literal["long", "short"]
    entry_time: int
    exit_time: int
    entry_price: float
    exit_price: float
    max_qty: float
    pnl: float
    return_pct: float
    fees: float
    bars: int


@dataclass(slots=True)
class _Trip:
    direction: Literal["long", "short"]
    entry_time: int
    max_qty: float
    entry_qty: float = 0.0
    entry_notional: float = 0.0
    exit_qty: float = 0.0
    exit_notional: float = 0.0
    fees: float = 0.0

    def enter(self, qty: float, price: float, fee: float) -> None:
        self.entry_qty += qty
        self.entry_notional += qty * price
        self.fees += fee

    def exit(self, qty: float, price: float, fee: float) -> None:
        self.exit_qty += qty
        self.exit_notional += qty * price
        self.fees += fee


@dataclass(frozen=True)
class Assets:
    """The symbol's base and quote assets. When None, they are guessed from the symbol name."""

    base: str | None = None
    quote: str | None = None

    def is_base(self, fill: Fill) -> bool:
        if self.base is not None:
            return fill.commission_asset == self.base
        return fill.symbol.startswith(fill.commission_asset)

    def is_quote(self, fill: Fill) -> bool:
        if self.quote is not None:
            return fill.commission_asset == self.quote
        return fill.symbol.endswith(fill.commission_asset)


def signed_qty(fill: Fill, assets: Assets | None = None) -> float:
    """Position change of a fill. A BUY whose commission is paid in the base asset adds only the
    net quantity received, as on Binance spot."""
    qty = float(fill.qty)
    if fill.side is Side.BUY:
        if (assets or Assets()).is_base(fill):
            qty -= float(fill.commission)
        return qty
    return -qty


def fill_fee_quote(fill: Fill, bnb_price: float | None, assets: Assets | None = None) -> float:
    """Value a commission in quote units.

    Quote-asset commission is taken as is, base-asset commission is valued at the fill price,
    BNB commission is valued at ``bnb_price``. BNB is ignored (0) when ``bnb_price`` is None.
    Any other commission asset is ignored (0).
    """
    resolved = assets or Assets()
    commission = float(fill.commission)
    if resolved.is_quote(fill):
        return commission
    if resolved.is_base(fill):
        return commission * float(fill.price)
    if fill.commission_asset == BNB and bnb_price is not None:
        return commission * bnb_price
    return 0.0


def build_round_trips(
    fills: Sequence[Fill],
    candle_times: Sequence[int],
    bnb_price: float | None = None,
    assets: Assets | None = None,
    dust: float = 0.0,
) -> tuple[list[RoundTrip], RoundTrip | None]:
    """Group fills into round trips (position leaves 0 and returns to 0).

    Returns the closed round trips and the round trip still open at the end, valued at the
    last fill. ``candle_times`` must be ascending; ``bars`` counts the candle times t with
    entry_time <= t < exit_time. Fees are valued by ``fill_fee_quote``.
    """
    builder = _Builder(bnb_price, assets or Assets(), dust)
    for fill in sorted(fills, key=lambda item: item.time):
        builder.apply(fill)
    closed = [_to_round_trip(trip, time, candle_times) for trip, time in builder.closed]
    open_rt = None
    if builder.trip is not None and builder.last is not None:
        builder.mark_open()
        open_rt = _to_round_trip(builder.trip, builder.last.time, candle_times)
    return closed, open_rt


class _Builder:
    def __init__(self, bnb_price: float | None, assets: Assets, dust: float = 0.0) -> None:
        self.bnb_price = bnb_price
        self.assets = assets
        # A position at or below one lot step cannot be sold on the exchange: it is dust, flat.
        self.flat = max(POSITION_EPS, dust)
        self.closed: list[tuple[_Trip, int]] = []
        self.position = 0.0
        self.trip: _Trip | None = None
        self.last: Fill | None = None

    def apply(self, fill: Fill) -> None:
        signed = signed_qty(fill, self.assets)
        qty = abs(signed)
        if qty <= POSITION_EPS:
            return
        self.last = fill
        price = float(fill.price)
        fee = fill_fee_quote(fill, self.bnb_price, self.assets)
        if self.trip is None:
            self._open(fill.time, signed, qty, price, fee)
        elif self.position * signed > 0:
            self.trip.enter(qty, price, fee)
            self.position += signed
            self.trip.max_qty = max(self.trip.max_qty, abs(self.position))
        else:
            self._reduce(fill.time, signed, qty, price, fee)

    def mark_open(self) -> None:
        """Value the still-open trip at the last fill price (its remaining quantity is exited)."""
        if self.trip is None or self.last is None:
            return
        self.trip.exit(abs(self.position), float(self.last.price), 0.0)

    def _open(self, time: int, signed: float, qty: float, price: float, fee: float) -> None:
        self.trip = _Trip(_direction(signed), time, max_qty=qty)
        self.trip.enter(qty, price, fee)
        self.position = signed

    def _reduce(self, time: int, signed: float, qty: float, price: float, fee: float) -> None:
        if self.trip is None:
            return
        close_qty = min(qty, abs(self.position))
        rest = qty - close_qty
        self.trip.exit(close_qty, price, fee * close_qty / qty)
        new_position = self.position + signed
        if abs(new_position) <= self.flat:
            self._close(time)
        elif new_position * self.position < 0:
            self._close(time)
            self._open(time, new_position, rest, price, fee * rest / qty)
        else:
            self.position = new_position

    def _close(self, time: int) -> None:
        if self.trip is not None:
            self.closed.append((self.trip, time))
        self.trip = None
        self.position = 0.0


def _direction(signed: float) -> Literal["long", "short"]:
    return "long" if signed > 0 else "short"


def _to_round_trip(trip: _Trip, exit_time: int, candle_times: Sequence[int]) -> RoundTrip:
    entry_price = trip.entry_notional / trip.entry_qty
    exit_price = trip.exit_notional / trip.exit_qty
    if trip.direction == "long":
        gross = trip.exit_notional - trip.entry_notional
    else:
        gross = trip.entry_notional - trip.exit_notional
    pnl = gross - trip.fees
    return_pct = pnl / trip.entry_notional * 100.0 if trip.entry_notional else 0.0
    return RoundTrip(
        direction=trip.direction,
        entry_time=trip.entry_time,
        exit_time=exit_time,
        entry_price=entry_price,
        exit_price=exit_price,
        max_qty=trip.max_qty,
        pnl=pnl,
        return_pct=return_pct,
        fees=trip.fees,
        bars=bisect_left(candle_times, exit_time) - bisect_left(candle_times, trip.entry_time),
    )
