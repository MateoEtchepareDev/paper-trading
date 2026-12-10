"""F28 phase A (backtest path): one candle at a time on a margin account. Hand numbers:
CROSS 3x (margin call 1.3, liquidation 1.1), hourly rate 0.01%, liquidation fee 2%.
Account: 2 BTC and 60,000 USDT borrowed at T0 (principal 60,000, no interest yet)."""

from decimal import Decimal

from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin import (
    HOUR_MS,
    Loan,
    MarginAccount,
    MarginStatus,
    candle_step,
    terms_for,
)
from papertrading.domain.exchange.margin_rules import default_margin_rules

D = Decimal
T0 = 1_700_000_000_000


def _account() -> MarginAccount:
    rules = default_margin_rules()
    tier = rules.tier(MarginMode.CROSS, 3)
    terms = terms_for(MarginMode.CROSS, tier, rules, None)
    return MarginAccount(
        terms,
        collateral={"BTC": D("2"), "USDT": D("60000")},
        loans={"USDT": Loan(D("60000"), D("0"), T0, 0)},
    )


def test_candle_at_2_5_hours_charges_3_hours_of_interest() -> None:
    # 60,000 x 0.0001 x 3 hours = 18 USDT. Low 40,000: collateral 80,000 + 60,000 = 140,000,
    # debt 60,018: level 2.33, OK.
    out = candle_step(_account(), "BTC", T0 + int(2.5 * HOUR_MS), D("40000"))
    assert out.liquidation is None
    assert out.account.interest_charged == D("18")
    assert out.account.loans["USDT"].interest == D("18")
    assert out.account.status({"BTC": D("40000")}) is MarginStatus.OK


def test_candle_low_in_the_band_is_a_margin_call_not_a_liquidation() -> None:
    # 0.4 h is 1 hour charged: 6 USDT, debt 60,006. Low 3,500: collateral 7,000 + 60,000 = 67,000;
    # level 67,000 / 60,006 = 1.1166, above 1.1 and at or under 1.3: a margin call.
    out = candle_step(_account(), "BTC", T0 + int(0.4 * HOUR_MS), D("3500"))
    assert out.liquidation is None
    assert out.account.interest_charged == D("6")
    assert out.account.status({"BTC": D("3500")}) is MarginStatus.MARGIN_CALL


def test_candle_low_at_3000_liquidates_at_the_worst_price() -> None:
    # 3 hours charged: debt 60,018. Low 3,000: collateral 6,000 + 60,000 = 66,000; level
    # 66,000 / 60,018 = 1.0997, at or under 1.1. The trigger low is (1.1 x 60,018 - 60,000) / 2
    # = 3,009.9, so a low of 3,000 is past it.
    out = candle_step(_account(), "BTC", T0 + int(2.5 * HOUR_MS), D("3000"))
    assert out.liquidation is not None
    assert out.liquidation.debt == D("60018")
    # Fee 2% of 60,018 = 1,200.36; returned 66,000 - 60,018 - 1,200.36 = 4,781.64.
    assert out.liquidation.fee == D("1200.36")
    assert out.liquidation.returned == D("4781.64")
    assert out.liquidation.shortfall == D("0")
    assert out.account.liquidations == 1
    assert out.account.loans == {}
