"""F25 margins, leverage cap, liquidation price and liquidation settlement.

Test table TESTUSDT (see test_f25_brackets.py):
  B1  0       to 50000    125x  mmr 0.005  cum 0
  B2  50000   to 250000    50x  mmr 0.01   cum 250
  B3  250000  open         20x  mmr 0.025  cum 4000

Liquidation formula (spec, signed size s, |s| = size):
  LP = (WB - TMM1 + UPNL1 + sum cum - sum s*EP) / (sum |s|*MMR - sum s)
  Isolated: TMM1 = UPNL1 = 0 and WB is the position's isolated margin.
The residual check below does not use the formula: balance = WB + UPNL, maintenance = MM from
the raw rows, and at LP the residual must be 0.
"""

from collections.abc import Sequence
from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.brackets import Bracket, BracketTable
from papertrading.domain.exchange.futures import (
    FuturesPosition,
    MarginMode,
    PositionSide,
    check_leverage,
    initial_margin,
    liquidation_price,
    maintenance_margin,
    margin_ratio,
    notional,
    settle_liquidation,
    unrealised_pnl,
)

D = Decimal
_ZERO = Decimal("0")
TOL = D("0.000001")
B1 = Bracket(D("0"), D("50000"), 125, D("0.005"), D("0"))
B2 = Bracket(D("50000"), D("250000"), 50, D("0.01"), D("250"))
B3 = Bracket(D("250000"), None, 20, D("0.025"), D("4000"))
TABLE = BracketTable("TESTUSDT", False, (B1, B2, B3))

# Raw rows for the independent check: floor, cap, mmr, cum.
RAW = [
    (D("0"), D("50000"), D("0.005"), D("0")),
    (D("50000"), D("250000"), D("0.01"), D("250")),
    (D("250000"), None, D("0.025"), D("4000")),
]


def mm_by_hand(n: Decimal) -> Decimal:
    for floor, cap, mmr, cum in RAW:
        if n >= floor and (cap is None or n < cap):
            return n * mmr - cum
    raise AssertionError("no bracket")


def residual(
    legs: Sequence[FuturesPosition],
    balance: Decimal,
    price: Decimal,
    other_upnl: Decimal = _ZERO,
    other_mm: Decimal = _ZERO,
) -> Decimal:
    """Margin balance minus maintenance margin at a price, computed without the formula."""
    upnl = sum((p.size * (price - p.entry_price) for p in legs), D("0")) + other_upnl
    mm = sum((mm_by_hand(abs(p.size) * price) for p in legs), D("0")) + other_mm
    return balance + upnl - mm


def pos(
    size: str, entry: str, side: PositionSide = PositionSide.BOTH, iso: str = "0"
) -> FuturesPosition:
    return FuturesPosition("TESTUSDT", side, D(size), D(entry), D(iso))


# Margins and cum (hand values on TABLE)
def test_notional_is_absolute_size_times_price() -> None:
    assert notional(D("2"), D("40000")) == D("80000")
    assert notional(D("-2"), D("40000")) == D("80000")


def test_maintenance_margin_uses_the_bracket_mmr_and_cum() -> None:
    # 40000 * 0.005 - 0 = 200 (B1)
    assert maintenance_margin(TABLE, D("40000")) == D("200")
    # 100000 * 0.01 - 250 = 750 (B2)
    assert maintenance_margin(TABLE, D("100000")) == D("750")
    # 300000 * 0.025 - 4000 = 3500 (B3)
    assert maintenance_margin(TABLE, D("300000")) == D("3500")


def test_maintenance_margin_is_continuous_at_the_bracket_edge() -> None:
    # at 250000: B2 gives 2500 - 250 = 2250, B3 gives 6250 - 4000 = 2250
    assert maintenance_margin(TABLE, D("249999.9999999")).quantize(D("0.01")) == D("2250.00")
    assert maintenance_margin(TABLE, D("250000")) == D("2250")


def test_initial_margin_is_notional_over_leverage() -> None:
    # 40000 / 10 = 4000; 80000 / 20 = 4000
    assert initial_margin(D("40000"), 10) == D("4000")
    assert initial_margin(D("80000"), 20) == D("4000")


def test_initial_margin_refuses_leverage_below_one() -> None:
    with pytest.raises(DomainError) as caught:
        initial_margin(D("40000"), 0)
    assert caught.value.info.code == "leverage_invalid"


def test_margin_ratio_is_maintenance_over_balance() -> None:
    # 750 / 1500 = 0.5; a balance of 0 or less is a margin call (infinite ratio)
    assert margin_ratio(D("750"), D("1500")) == D("0.5")
    assert margin_ratio(D("750"), D("0")) == D("Infinity")


def test_unrealised_pnl_at_mark_for_long_and_short() -> None:
    # long 2 bought at 40000, mark 41000: 2 * 1000 = 2000; short gets the opposite sign
    assert unrealised_pnl(pos("2", "40000"), D("41000")) == D("2000")
    assert unrealised_pnl(pos("-2", "40000"), D("41000")) == D("-2000")
    assert unrealised_pnl(pos("0", "40000"), D("41000")) == D("0")


# Leverage cap (125x refused above the first bracket)
def test_125x_is_allowed_in_the_first_bracket_only() -> None:
    check_leverage(TABLE, 125, D("40000"))
    with pytest.raises(DomainError) as caught:
        check_leverage(TABLE, 125, D("60000"))
    assert caught.value.info.code == "leverage_above_bracket"
    assert caught.value.info.location == "leverage"
    assert "50x" in (caught.value.info.hint or "")


def test_leverage_cap_follows_the_notional_bracket() -> None:
    check_leverage(TABLE, 50, D("100000"))
    with pytest.raises(DomainError):
        check_leverage(TABLE, 51, D("100000"))
    with pytest.raises(DomainError):
        check_leverage(TABLE, 21, D("300000"))


def test_leverage_below_one_is_refused() -> None:
    with pytest.raises(DomainError) as caught:
        check_leverage(TABLE, 0, D("40000"))
    assert caught.value.info.code == "leverage_invalid"


# Liquidation price (hand values, rounded to cents)
#
# Case 1, isolated long, one-way: s = 1, EP 40000, WB 4000 (10x), B1.
#   num = 4000 + 0 - 1*40000 = -36000; den = 1*0.005 - 1 = -0.995; LP = 36000 / 0.995 = 36180.90
#   balance at LP: 4000 + (36180.90 - 40000) = 180.90 = MM = 36180.90 * 0.005 = 180.90
def test_isolated_long_one_way() -> None:
    lp = liquidation_price(TABLE, [pos("1", "40000", iso="4000")], D("4000"), MarginMode.ISOLATED)
    assert lp is not None
    assert lp.quantize(D("0.01")) == D("36180.90")


# Case 2, isolated short, one-way: s = -1, EP 40000, WB 4000.
#   num = 4000 + 0 - (-1)*40000 = 44000; den = 1*0.005 - (-1) = 1.005; LP = 43781.09
def test_isolated_short_one_way() -> None:
    lp = liquidation_price(TABLE, [pos("-1", "40000", iso="4000")], D("4000"), MarginMode.ISOLATED)
    assert lp is not None
    assert lp.quantize(D("0.01")) == D("43781.09")


# Case 3, cross long, one-way, with another contract: TMM1 = 500, UPNL1 = +1000.
#   num = 4000 - 500 + 1000 + 0 - 40000 = -35500; den = -0.995; LP = 35678.39
def test_cross_long_one_way_with_other_contracts() -> None:
    lp = liquidation_price(
        TABLE,
        [pos("1", "40000")],
        D("4000"),
        MarginMode.CROSS,
        other_tmm=D("500"),
        other_upnl=D("1000"),
    )
    assert lp is not None
    assert lp.quantize(D("0.01")) == D("35678.39")


def test_cross_short_one_way_without_others_matches_isolated_when_wallet_is_the_margin() -> None:
    # cross and isolated give the same price for a single position whose wallet is its margin
    cross = liquidation_price(TABLE, [pos("-1", "40000")], D("4000"), MarginMode.CROSS)
    iso = liquidation_price(TABLE, [pos("-1", "40000", iso="4000")], D("4000"), MarginMode.ISOLATED)
    assert cross == iso
    assert cross is not None and cross.quantize(D("0.01")) == D("43781.09")


# Case 4, cross hedge: LONG 1 and SHORT 0.5 both at 40000, wallet 5000.
#   num = 5000 - (1*40000) - (-0.5*40000) = 5000 - 40000 + 20000 = -15000
#   den = (1*0.005 + 0.5*0.005) - (1 + (-0.5)) = 0.0075 - 0.5 = -0.4925
#   LP = 15000 / 0.4925 = 30456.85
def test_cross_hedge_long_and_short_legs() -> None:
    legs = [
        pos("1", "40000", PositionSide.LONG),
        pos("-0.5", "40000", PositionSide.SHORT),
    ]
    lp = liquidation_price(TABLE, legs, D("5000"), MarginMode.CROSS)
    assert lp is not None
    assert lp.quantize(D("0.01")) == D("30456.85")


def test_isolated_hedge_takes_one_leg_and_ignores_the_other() -> None:
    # the long leg alone, isolated with 4000: the same price as case 1
    legs = [pos("1", "40000", PositionSide.LONG, iso="4000")]
    lp = liquidation_price(TABLE, legs, D("4000"), MarginMode.ISOLATED)
    assert lp is not None and lp.quantize(D("0.01")) == D("36180.90")
    with pytest.raises(DomainError) as caught:
        liquidation_price(
            TABLE,
            [pos("1", "40000", PositionSide.LONG), pos("-0.5", "40000", PositionSide.SHORT)],
            D("5000"),
            MarginMode.ISOLATED,
        )
    assert caught.value.info.code == "position_invalid"


# Case 5, bracket recompute: SHORT 1 at 48000 (B1), isolated 4800.
#   First pass in B1: LP1 = (4800 + 48000) / 1.005 = 52537.31; its notional is in B2, so recompute.
#   B2 (cum 250, mmr 0.01): LP2 = (4800 + 250 + 48000) / 1.01 = 53050 / 1.01 = 52524.75
#   Its notional 52524.75 is in B2, so it is the answer.
def test_bracket_is_recomputed_when_the_price_moves_into_another_bracket() -> None:
    lp = liquidation_price(TABLE, [pos("-1", "48000", iso="4800")], D("4800"), MarginMode.ISOLATED)
    assert lp is not None
    assert lp.quantize(D("0.01")) == D("52524.75")
    assert lp > D("50000")
    assert abs(residual([pos("-1", "48000")], D("4800"), lp)) < TOL


# Case 6, bracket recompute from B3 to B2: LONG 10 at 30000 (B3, notional 300000), cross 60000.
#   B3: LP1 = (60000 + 4000 - 300000) / (10*0.025 - 10) = 236000 / 9.75 = 24205.13
#   LP1 notional 242051 is in B2, so B2: LP2 = (60000 + 250 - 300000) / (10*0.01 - 10)
#   = 239750 / 9.9 = 24217.17, notional 242171.7 in B2.
def test_bracket_recompute_from_the_top_bracket_down() -> None:
    legs = [pos("10", "30000")]
    lp = liquidation_price(TABLE, legs, D("60000"), MarginMode.CROSS)
    assert lp is not None
    assert lp.quantize(D("0.01")) == D("24217.17")
    assert abs(residual(legs, D("60000"), lp)) < TOL


def test_no_position_has_no_liquidation_price() -> None:
    assert liquidation_price(TABLE, [], D("4000"), MarginMode.CROSS) is None
    assert liquidation_price(TABLE, [pos("0", "40000")], D("4000"), MarginMode.CROSS) is None


def test_a_wallet_that_can_never_be_hit_gives_zero() -> None:
    # long 1 at 40000 with a huge wallet: the formula gives a negative price, shown as 0
    lp = liquidation_price(TABLE, [pos("1", "40000")], D("1000000"), MarginMode.CROSS)
    assert lp == D("0")


# Independent check: at LP, the margin balance equals the maintenance margin
CASES = [
    (
        "isolated long one-way",
        [pos("1", "40000", iso="4000")],
        D("4000"),
        MarginMode.ISOLATED,
        D("0"),
        D("0"),
    ),
    (
        "isolated short one-way",
        [pos("-1", "40000", iso="4000")],
        D("4000"),
        MarginMode.ISOLATED,
        D("0"),
        D("0"),
    ),
    (
        "cross long with others",
        [pos("1", "40000")],
        D("4000"),
        MarginMode.CROSS,
        D("500"),
        D("1000"),
    ),
    (
        "cross short with others",
        [pos("-1", "40000")],
        D("4000"),
        MarginMode.CROSS,
        D("500"),
        D("-300"),
    ),
    (
        "cross hedge",
        [pos("1", "40000", PositionSide.LONG), pos("-0.5", "40000", PositionSide.SHORT)],
        D("5000"),
        MarginMode.CROSS,
        D("0"),
        D("0"),
    ),
    (
        "isolated short recompute",
        [pos("-1", "48000", iso="4800")],
        D("4800"),
        MarginMode.ISOLATED,
        D("0"),
        D("0"),
    ),
    ("cross long recompute", [pos("10", "30000")], D("60000"), MarginMode.CROSS, D("0"), D("0")),
]


@pytest.mark.parametrize(("name", "legs", "balance", "mode", "tmm", "upnl"), CASES)
def test_margin_balance_equals_maintenance_margin_at_liquidation_price(
    name: str,
    legs: list[FuturesPosition],
    balance: Decimal,
    mode: MarginMode,
    tmm: Decimal,
    upnl: Decimal,
) -> None:
    lp = liquidation_price(TABLE, legs, balance, mode, other_tmm=tmm, other_upnl=upnl)
    assert lp is not None, name
    # the other contracts' balance and maintenance are zero when isolated
    other_upnl = D("0") if mode is MarginMode.ISOLATED else upnl
    other_mm = D("0") if mode is MarginMode.ISOLATED else tmm
    assert abs(residual(legs, balance, lp, other_upnl, other_mm)) < TOL, name


# Liquidation settlement
def test_isolated_20x_long_is_closed_at_lp_and_the_fee_leaves_margin_at_zero() -> None:
    # 20x: IM = 40000 / 20 = 2000. LP = (2000 - 40000) / (0.005 - 1) = 38190.95 (B1)
    # realised = 1 * (38190.954774 - 40000) = -1809.045226
    # fee = MM at LP = 38190.954774 * 0.005 = 190.954774
    # margin left = 2000 - 1809.045226 - 190.954774 = 0
    legs = [pos("1", "40000", iso="2000")]
    lp = liquidation_price(TABLE, legs, D("2000"), MarginMode.ISOLATED)
    assert lp is not None
    assert lp.quantize(D("0.01")) == D("38190.95")
    settled = settle_liquidation(TABLE, legs[0], lp, MarginMode.ISOLATED, D("2000"))
    assert settled.realised_pnl.quantize(D("0.01")) == D("-1809.05")
    assert settled.clearance_fee.quantize(D("0.01")) == D("190.95")
    assert abs(settled.margin_left) < D("0.0001")
    assert settled.clearance_fee == maintenance_margin(TABLE, notional(D("1"), lp))


def test_cross_liquidation_keeps_what_remains_in_the_wallet() -> None:
    # wallet 10000, long 1 at 40000: LP = (10000 - 40000) / -0.995 = 30150.75
    # realised = 30150.753769 - 40000 = -9849.246231
    # wallet left = 150.753769, which equals MM at LP
    legs = [pos("1", "40000")]
    lp = liquidation_price(TABLE, legs, D("10000"), MarginMode.CROSS)
    assert lp is not None
    assert lp.quantize(D("0.01")) == D("30150.75")
    settled = settle_liquidation(TABLE, legs[0], lp, MarginMode.CROSS, D("10000"))
    assert settled.clearance_fee == D("0")
    assert abs(settled.margin_left - mm_by_hand(notional(D("1"), lp))) < TOL
