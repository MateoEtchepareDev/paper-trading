"""F25 funding sign and totals, reduce-only, mode-change refusals and position checks.

Funding: cash to the account = -size * mark * rate (a long pays when the rate is positive).
"""

from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.futures import (
    FuturesPosition,
    MarginMode,
    PositionMode,
    PositionSide,
    change_margin_mode,
    change_position_mode,
    funding_cash_flow,
    reduce_only_quantity,
    reduce_only_survives,
)
from papertrading.domain.models import Side

D = Decimal


def open_pos(symbol: str, size: str) -> FuturesPosition:
    return FuturesPosition(symbol, PositionSide.BOTH, D(size), D("40000"))


# Funding
def test_long_pays_when_the_rate_is_positive() -> None:
    # 2 * 50000 * 0.0001 = 10 notional-rate; the long pays 10
    assert funding_cash_flow(D("2"), D("50000"), D("0.0001")) == D("-10")


def test_short_receives_when_the_rate_is_positive() -> None:
    assert funding_cash_flow(D("-2"), D("50000"), D("0.0001")) == D("10")


def test_negative_rate_flips_the_payment() -> None:
    assert funding_cash_flow(D("2"), D("50000"), D("-0.0001")) == D("10")
    assert funding_cash_flow(D("-2"), D("50000"), D("-0.0001")) == D("-10")


def test_run_funding_total_by_hand() -> None:
    # long 2, three funding times at (mark, rate):
    #   (50000, 0.0001): -2*50000*0.0001   = -10.0
    #   (51000, 0.0002): -2*51000*0.0002   = -20.4
    #   (49000, -0.0001): -2*49000*-0.0001 = +9.8
    # total = -20.6
    events = [(D("50000"), D("0.0001")), (D("51000"), D("0.0002")), (D("49000"), D("-0.0001"))]
    total = sum((funding_cash_flow(D("2"), mark, rate) for mark, rate in events), D("0"))
    assert total == D("-20.6")


# Reduce-only
def test_reduce_only_fills_at_most_the_position_and_never_flips_it() -> None:
    # long 2: a SELL of 1 reduces to 1; a SELL of 3 is capped at 2 (cannot flip to short)
    assert reduce_only_quantity(D("2"), Side.SELL, D("1")) == D("1")
    assert reduce_only_quantity(D("2"), Side.SELL, D("3")) == D("2")
    # short 2: a BUY of 5 is capped at 2
    assert reduce_only_quantity(D("-2"), Side.BUY, D("5")) == D("2")


@pytest.mark.parametrize(
    ("size", "side", "code"),
    [
        ("2", Side.BUY, "reduce_only_grows_position"),  # adds to a long
        ("-2", Side.SELL, "reduce_only_grows_position"),  # adds to a short
        ("0", Side.SELL, "reduce_only_no_position"),  # nothing to reduce
    ],
)
def test_reduce_only_is_refused_when_it_would_grow_or_there_is_no_position(
    size: str, side: Side, code: str
) -> None:
    with pytest.raises(DomainError) as caught:
        reduce_only_quantity(D(size), side, D("1"))
    assert caught.value.info.code == code
    assert caught.value.info.location == "reduce_only"


def test_reduce_only_quantity_must_be_positive() -> None:
    with pytest.raises(DomainError) as caught:
        reduce_only_quantity(D("2"), Side.SELL, D("0"))
    assert caught.value.info.code == "order_shape"


def test_resting_reduce_only_order_is_cancelled_when_the_position_is_gone_or_grows() -> None:
    assert reduce_only_survives(D("2"), Side.SELL) is True
    assert reduce_only_survives(D("-2"), Side.BUY) is True
    assert reduce_only_survives(D("0"), Side.SELL) is False  # position closed
    assert reduce_only_survives(D("2"), Side.BUY) is False  # flipped to growing
    assert reduce_only_survives(D("-2"), Side.SELL) is False


# Mode changes
def test_margin_mode_changes_when_the_symbol_is_flat_with_no_orders() -> None:
    assert (
        change_margin_mode("BTCUSDT", MarginMode.CROSS, MarginMode.ISOLATED, [], ())
        is MarginMode.ISOLATED
    )


def test_margin_mode_change_is_refused_with_an_open_position_on_that_symbol() -> None:
    with pytest.raises(DomainError) as caught:
        change_margin_mode(
            "BTCUSDT",
            MarginMode.CROSS,
            MarginMode.ISOLATED,
            [open_pos("BTCUSDT", "1")],
            (),
        )
    assert caught.value.info.code == "mode_change_refused"
    assert caught.value.info.location == "margin_mode"


def test_margin_mode_change_is_refused_with_an_open_order_on_that_symbol() -> None:
    with pytest.raises(DomainError) as caught:
        change_margin_mode("BTCUSDT", MarginMode.CROSS, MarginMode.ISOLATED, [], ("BTCUSDT",))
    assert caught.value.info.code == "mode_change_refused"


def test_margin_mode_change_ignores_other_symbols() -> None:
    result = change_margin_mode(
        "BTCUSDT",
        MarginMode.CROSS,
        MarginMode.ISOLATED,
        [open_pos("ETHUSDT", "1")],
        ("ETHUSDT",),
    )
    assert result is MarginMode.ISOLATED


def test_position_mode_changes_when_flat_and_without_orders() -> None:
    assert (
        change_position_mode(PositionMode.ONE_WAY, PositionMode.HEDGE, [], 0) is PositionMode.HEDGE
    )
    flat = [open_pos("BTCUSDT", "0")]
    assert (
        change_position_mode(PositionMode.ONE_WAY, PositionMode.HEDGE, flat, 0)
        is PositionMode.HEDGE
    )


def test_position_mode_change_is_refused_with_any_open_position_or_order() -> None:
    with pytest.raises(DomainError) as caught:
        change_position_mode(
            PositionMode.ONE_WAY, PositionMode.HEDGE, [open_pos("ETHUSDT", "1")], 0
        )
    assert caught.value.info.code == "mode_change_refused"
    with pytest.raises(DomainError):
        change_position_mode(PositionMode.ONE_WAY, PositionMode.HEDGE, [], 1)


def test_same_mode_request_is_a_no_op_even_with_positions() -> None:
    result = change_position_mode(
        PositionMode.ONE_WAY, PositionMode.ONE_WAY, [open_pos("ETHUSDT", "1")], 3
    )
    assert result is PositionMode.ONE_WAY


# Position checks
@pytest.mark.parametrize(
    ("side", "size", "entry", "iso", "location"),
    [
        (PositionSide.LONG, "-1", "40000", "0", "size"),
        (PositionSide.SHORT, "1", "40000", "0", "size"),
        (PositionSide.BOTH, "1", "0", "0", "entry_price"),
        (PositionSide.BOTH, "1", "40000", "-1", "isolated_margin"),
    ],
)
def test_invalid_positions_are_refused(
    side: PositionSide, size: str, entry: str, iso: str, location: str
) -> None:
    with pytest.raises(DomainError) as caught:
        FuturesPosition("BTCUSDT", side, D(size), D(entry), D(iso))
    assert caught.value.info.code == "position_invalid"
    assert caught.value.info.location == location
