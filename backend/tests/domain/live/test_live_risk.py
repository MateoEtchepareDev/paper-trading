"""F16 risk stops (domain, pure): loss, profit, and the two price levels."""

from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.live.risk import (
    RiskStops,
    equity_hit,
    price_hit,
    validate_stops,
)

D = Decimal


def test_loss_limit_hits_at_and_below_the_floor() -> None:
    stops = RiskStops(stop_loss_pct=D("5"))
    assert equity_hit(stops, D("100"), D("95.01")) is None
    hit = equity_hit(stops, D("100"), D("95"))
    assert hit is not None and hit.reason == "stop_loss"
    assert equity_hit(stops, D("100"), D("80")) is not None


def test_profit_target_hits_at_and_above_the_ceiling() -> None:
    stops = RiskStops(take_profit_pct=D("10"))
    assert equity_hit(stops, D("200"), D("219.99")) is None
    hit = equity_hit(stops, D("200"), D("220"))
    assert hit is not None and hit.reason == "take_profit"


def test_no_stops_never_hit() -> None:
    assert equity_hit(RiskStops(), D("100"), D("0")) is None
    assert price_hit(RiskStops(), D("1")) is None


def test_price_levels_hit_at_the_level() -> None:
    stops = RiskStops(stop_below=D("90"), stop_above=D("110"))
    assert price_hit(stops, D("91")) is None
    below = price_hit(stops, D("90"))
    assert below is not None and below.reason == "stop_below"
    above = price_hit(stops, D("110.5"))
    assert above is not None and above.reason == "stop_above"


def test_describe_lists_the_set_stops() -> None:
    stops = RiskStops(stop_loss_pct=D("5"), stop_above=D("110"))
    assert stops.describe() == ["loss 5%", "price above 110"]


@pytest.mark.parametrize(
    "stops",
    [
        RiskStops(stop_loss_pct=D("0")),
        RiskStops(take_profit_pct=D("100")),
        RiskStops(stop_below=D("0")),
        RiskStops(stop_below=D("120"), stop_above=D("110")),
    ],
)
def test_invalid_stops_are_refused_with_the_field_name(stops: RiskStops) -> None:
    with pytest.raises(DomainError) as refused:
        validate_stops(stops)
    assert refused.value.info.location in {
        "stop_loss_pct",
        "take_profit_pct",
        "stop_below",
        "stop_above",
    }
