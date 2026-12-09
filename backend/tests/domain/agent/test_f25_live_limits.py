"""F25 B3: the agent hard limits for futures orders, max leverage and the least distance from the
mark to the liquidation price. The liquidation prices are worked by hand in the comments."""

from decimal import Decimal

import pytest

from papertrading.domain.agent.limits import (
    Facts,
    Limits,
    OrderIntent,
    check_order,
    liquidation_distance_pct,
    tighten,
)
from papertrading.domain.errors import DomainError

D = Decimal
MARK = D("50000")
NOW = 1_800_000_000_000


def facts() -> Facts:
    return Facts(
        now=NOW,
        symbols=("BTCUSDT",),
        budget=D("1000"),
        position_value=D("0"),
        orders_last_hour=0,
        last_order_time=None,
        open_orders=0,
        last_price=MARK,
        fresh=True,
    )


def futures_buy(leverage: int, distance: str) -> OrderIntent:
    return OrderIntent(
        symbol="BTCUSDT",
        side="BUY",
        order_type="MARKET",
        notional=D("100"),
        price=None,
        leverage=D(leverage),
        liquidation_distance_pct=D(distance),
    )


def test_the_liquidation_distance_is_worked_from_the_isolated_formula() -> None:
    # Isolated long, entry 50,000, MMR 0.4%: LP = EP x (1 - 1/L) / (1 - MMR).
    # 10x: 50,000 x 0.9 / 0.996 = 45,180.72; distance (50,000 - 45,180.72) / 50,000 = 9.64%.
    # 5x:  50,000 x 0.8 / 0.996 = 40,160.64; distance 19.68%.
    ten = D(50000) * D("0.9") / D("0.996")
    five = D(50000) * D("0.8") / D("0.996")
    assert round(liquidation_distance_pct(ten, MARK), 2) == D("9.64")
    assert round(liquidation_distance_pct(five, MARK), 2) == D("19.68")


def test_an_order_above_the_maximum_leverage_is_refused_with_field_errors() -> None:
    limits = Limits(max_leverage=10)
    refusal = check_order(limits, futures_buy(20, "20"), facts())
    assert refusal is not None
    assert refusal.limit == "max_leverage"
    assert refusal.allowed == "10"
    error = refusal.error()
    assert error.info.code == "agent_limit"
    assert error.info.details["limit"] == "max_leverage"


def test_an_order_at_the_maximum_leverage_goes_through() -> None:
    assert check_order(Limits(max_leverage=10), futures_buy(10, "20"), facts()) is None


def test_an_order_closer_to_liquidation_than_the_limit_is_refused() -> None:
    # 10x leaves the liquidation price 9.64% from the mark: under a 10% minimum, so refused.
    # 5x leaves it 19.68% away: allowed.
    limits = Limits(max_leverage=20, max_liquidation_distance_pct=D("10"))
    refusal = check_order(limits, futures_buy(10, "9.64"), facts())
    assert refusal is not None
    assert refusal.limit == "max_liquidation_distance_pct"
    assert check_order(limits, futures_buy(5, "19.68"), facts()) is None


def test_the_agent_can_only_tighten_the_futures_limits() -> None:
    limits = Limits(max_leverage=10, max_liquidation_distance_pct=D("10"))
    tightened = tighten(limits, {"max_leverage": "5", "max_liquidation_distance_pct": "15"})
    assert tightened.max_leverage == 5
    assert tightened.max_liquidation_distance_pct == D("15")
    with pytest.raises(DomainError) as loosened_leverage:
        tighten(limits, {"max_leverage": "20"})
    assert loosened_leverage.value.info.code == "limit_loosened"
    with pytest.raises(DomainError) as loosened_distance:
        tighten(limits, {"max_liquidation_distance_pct": "5"})
    assert loosened_distance.value.info.code == "limit_loosened"


def test_spot_orders_carry_no_futures_fields_and_are_not_checked() -> None:
    spot = OrderIntent(
        symbol="BTCUSDT", side="BUY", order_type="MARKET", notional=D("100"), price=None
    )
    assert check_order(Limits(max_leverage=1), spot, facts()) is None
