"""Risk stops of a live run: a loss limit, a profit target and two price levels (F16).

Equity stops are checked on the run's equity after each candle; price stops on each trade price.
"""

from dataclasses import dataclass
from decimal import Decimal

from papertrading.domain.errors import fmt_decimal, shape_error

_ZERO = Decimal("0")
_HUNDRED = Decimal("100")

STOP_LOSS = "stop_loss"
TAKE_PROFIT = "take_profit"
STOP_BELOW = "stop_below"
STOP_ABOVE = "stop_above"


@dataclass(frozen=True, slots=True)
class RiskStops:
    stop_loss_pct: Decimal | None = None
    take_profit_pct: Decimal | None = None
    stop_below: Decimal | None = None
    stop_above: Decimal | None = None

    def describe(self) -> list[str]:
        parts: list[str] = []
        if self.stop_loss_pct is not None:
            parts.append(f"loss {fmt_decimal(self.stop_loss_pct)}%")
        if self.take_profit_pct is not None:
            parts.append(f"profit {fmt_decimal(self.take_profit_pct)}%")
        if self.stop_below is not None:
            parts.append(f"price below {fmt_decimal(self.stop_below)}")
        if self.stop_above is not None:
            parts.append(f"price above {fmt_decimal(self.stop_above)}")
        return parts


@dataclass(frozen=True, slots=True)
class RiskHit:
    reason: str
    detail: str


def validate_stops(stops: RiskStops) -> None:
    for name, pct in (
        ("stop_loss_pct", stops.stop_loss_pct),
        ("take_profit_pct", stops.take_profit_pct),
    ):
        if pct is not None and not (_ZERO < pct < _HUNDRED):
            raise shape_error(name, f"{name} must be above 0 and below 100")
    for name, level in (("stop_below", stops.stop_below), ("stop_above", stops.stop_above)):
        if level is not None and level <= _ZERO:
            raise shape_error(name, f"{name} must be greater than 0")
    if (
        stops.stop_below is not None
        and stops.stop_above is not None
        and stops.stop_below >= stops.stop_above
    ):
        raise shape_error("stop_above", "stop_above must be above stop_below")


def equity_hit(stops: RiskStops, start: Decimal, equity: Decimal) -> RiskHit | None:
    """The loss limit or the profit target, against the run's starting equity."""
    if stops.stop_loss_pct is not None:
        floor = start * (1 - stops.stop_loss_pct / _HUNDRED)
        if equity <= floor:
            return RiskHit(STOP_LOSS, f"equity {fmt_decimal(equity)} reached the loss limit")
    if stops.take_profit_pct is not None:
        ceiling = start * (1 + stops.take_profit_pct / _HUNDRED)
        if equity >= ceiling:
            return RiskHit(TAKE_PROFIT, f"equity {fmt_decimal(equity)} reached the profit target")
    return None


def price_hit(stops: RiskStops, price: Decimal) -> RiskHit | None:
    """A price level crossed by the last trade price."""
    if stops.stop_below is not None and price <= stops.stop_below:
        return RiskHit(STOP_BELOW, f"price {fmt_decimal(price)} is at or below the level")
    if stops.stop_above is not None and price >= stops.stop_above:
        return RiskHit(STOP_ABOVE, f"price {fmt_decimal(price)} is at or above the level")
    return None
