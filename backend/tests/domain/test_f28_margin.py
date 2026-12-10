"""F28 phase A (A1, A2): the spot margin account as pure state. Every number is worked by hand in
the comment beside it. Hour slots: a loan opened at 0 is charged at each started hour."""

from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin import (
    HOUR_MS,
    KIND_BORROW,
    KIND_OUT,
    KIND_REPAY,
    KIND_TICK,
    Loan,
    MarginAccount,
    MarginCommand,
    MarginStatus,
    MarginTerms,
    apply_command,
    terms_for,
)
from papertrading.domain.exchange.margin_rules import (
    DEFAULT_MARGIN_DATA,
    default_margin_rules,
    load_margin_rules,
    margin_rules_to_data,
    parse_margin_rules,
)

D = Decimal
H = HOUR_MS
T0 = 1_700_000_000_000
CROSS_3 = MarginTerms(MarginMode.CROSS, 3, D("1.3"), D("1.1"), D("0.0001"), D("0.02"))
ISO_3 = MarginTerms(
    MarginMode.ISOLATED, 3, D("1.2"), D("1.18"), D("0.0001"), D("0.02"), "BTCUSDT", ("BTC", "USDT")
)
BTC50 = {"BTC": D("50000")}


def cross(collateral: dict[str, D], loans: dict[str, Loan]) -> MarginAccount:
    return MarginAccount(CROSS_3, collateral=collateral, loans=loans)


def test_a1_interest_2_5_hours_is_3_hours_charged() -> None:
    # 1,000 x 0.0001 per hour = 0.10 per hour; 2.5 h open rounds up to 3 hours: 0.30.
    acc = MarginAccount(CROSS_3, collateral={"USDT": D("1000")}).borrow("USDT", D("1000"), T0, {})
    acc = acc.accrue(T0 + 5 * H // 2)
    assert acc.loans["USDT"].interest == D("0.30")
    assert acc.interest_charged == D("0.30")


def test_a1_interest_0_4_hours_is_1_hour_charged() -> None:
    # 0.4 h open rounds up to 1 hour: 1,000 x 0.0001 x 1 = 0.10.
    acc = MarginAccount(CROSS_3).transfer_in("USDT", D("1000"), T0)
    acc = acc.borrow("USDT", D("1000"), T0, {})
    assert acc.accrue(T0 + 4 * H // 10).loans["USDT"].interest == D("0.10")


def test_a1_repay_after_1_5_hours_settles_interest_first() -> None:
    # Interest at 1.5 h: ceil(1.5) = 2 hours, 1,000 x 0.0001 x 2 = 0.20. Owed 1,000.20.
    # Collateral 1,000 deposited and 1,000 borrowed (credited) = 2,000; level 2.0 at the borrow.
    acc = MarginAccount(CROSS_3).transfer_in("USDT", D("1000"), T0)
    acc = acc.borrow("USDT", D("1000"), T0, {})
    acc = acc.repay("USDT", D("1000.20"), T0 + 3 * H // 2, {})
    assert "USDT" not in acc.loans
    assert acc.interest_charged == D("0.20")
    assert acc.collateral["USDT"] == D("2000") - D("1000.20")


def test_a1_repay_above_owed_is_refused() -> None:
    acc = (
        MarginAccount(CROSS_3).transfer_in("USDT", D("1000"), T0).borrow("USDT", D("1000"), T0, {})
    )
    with pytest.raises(DomainError) as err:
        acc.repay("USDT", D("1000.21"), T0 + 3 * H // 2, {})
    assert err.value.info.code == "margin_repay_too_large"


def test_a1_cross_margin_level_is_1_6658() -> None:
    # 2 BTC x 50,000 = 100,000; debt 60,000 + 30 interest = 60,030; 100,000 / 60,030 = 1.66583.
    acc = cross({"BTC": D("2")}, {"USDT": Loan(D("60000"), D("30"), T0, 0)})
    level = acc.level(BTC50)
    assert level is not None
    assert level.quantize(D("0.0001")) == D("1.6658")


def test_a2_cross_margin_call_and_liquidation_prices() -> None:
    # Margin call at level 1.3: P = 1.3 x 60,030 / 2 = 39,019.50.
    # Liquidation at level 1.1: P = 1.1 x 60,030 / 2 = 33,016.50.
    acc = cross({"BTC": D("2")}, {"USDT": Loan(D("60000"), D("30"), T0, 0)})
    assert acc.trigger_price("BTC", D("1.3"), BTC50) == D("39019.5")
    assert acc.trigger_price("BTC", D("1.1"), BTC50) == D("33016.5")


def test_a2_cross_level_status_bands() -> None:
    acc = cross({"BTC": D("2")}, {"USDT": Loan(D("60000"), D("30"), T0, 0)})
    assert acc.status({"BTC": D("39019.5")}) is MarginStatus.MARGIN_CALL  # level 1.3: at the call
    assert acc.status({"BTC": D("39020")}) is MarginStatus.OK  # 78,040 / 60,030 = 1.3002
    assert acc.status({"BTC": D("33000")}) is MarginStatus.LIQUIDATION  # 1.0994 <= 1.1


def test_a2_cross_liquidation_fee_and_return() -> None:
    # 2 BTC sold at 33,000 = 66,000. Debt 60,030. Fee 2% x 60,030 = 1,200.60.
    # Returned to spot: 66,000 - 60,030 - 1,200.60 = 4,769.40.
    acc = cross({"BTC": D("2")}, {"USDT": Loan(D("60000"), D("30"), T0, 0)})
    out = apply_command(acc, MarginCommand(KIND_TICK, T0, prices={"BTC": D("33000")}))
    assert out.liquidation is not None
    assert out.liquidation.proceeds == D("66000")
    assert out.liquidation.debt == D("60030")
    assert out.liquidation.fee == D("1200.60")
    assert out.liquidation.returned == D("4769.40")
    assert out.liquidation.shortfall == D("0")
    assert out.account.collateral == {}
    assert out.account.loans == {}
    assert out.account.liquidations == 1


def test_a2_isolated_3x_level_and_trigger() -> None:
    # 0.06 BTC at 50,000 = 3,000; debt 2,000 USDT; level 1.5.
    # Liquidation at 1.18: BTC price = 1.18 x 2,000 / 0.06 = 39,333.33.
    acc = MarginAccount(
        ISO_3, collateral={"BTC": D("0.06")}, loans={"USDT": Loan(D("2000"), D("0"), T0, 0)}
    )
    assert acc.level(BTC50) == D("1.5")
    price = acc.trigger_price("BTC", D("1.18"), BTC50)
    assert price is not None
    assert price.quantize(D("0.01")) == D("39333.33")


def test_a2_refused_borrow_takes_level_under_the_call() -> None:
    # 0.06 BTC (3,000) with 2,000 debt. Borrow 5,000 more: assets 3,000 + 5,000 = 8,000 and
    # debt 7,000, level 8,000 / 7,000 = 1.1429, under the call of 1.2: refused.
    acc = MarginAccount(
        ISO_3, collateral={"BTC": D("0.06")}, loans={"USDT": Loan(D("2000"), D("0"), T0, 0)}
    )
    with pytest.raises(DomainError) as err:
        acc.borrow("USDT", D("5000"), T0, BTC50)
    assert err.value.info.code == "margin_level_too_low"


def test_a2_refused_transfer_out_leaves_level_under_the_call() -> None:
    # 2 BTC, debt 60,030. Taking 1 BTC out leaves 50,000 / 60,030 = 0.8331, under 1.3: refused.
    acc = cross({"BTC": D("2")}, {"USDT": Loan(D("60000"), D("30"), T0, 0)})
    with pytest.raises(DomainError) as err:
        acc.transfer_out("BTC", D("1"), T0, BTC50)
    assert err.value.info.code == "margin_level_too_low"


def test_a2_transfer_out_that_keeps_the_level_is_allowed() -> None:
    # Taking 0.1 BTC out leaves 1.9 x 50,000 = 95,000; 95,000 / 60,030 = 1.5825 > 1.3: allowed.
    acc = cross({"BTC": D("2")}, {"USDT": Loan(D("60000"), D("30"), T0, 0)})
    assert acc.transfer_out("BTC", D("0.1"), T0, BTC50).collateral["BTC"] == D("1.9")


def test_a2_isolated_refuses_an_asset_outside_the_pair() -> None:
    acc = MarginAccount(ISO_3)
    with pytest.raises(DomainError) as err:
        acc.transfer_in("ETH", D("1"), T0)
    assert err.value.info.code == "margin_asset_not_allowed"


def test_a2_repay_without_a_loan_is_refused() -> None:
    with pytest.raises(DomainError) as err:
        MarginAccount(CROSS_3).repay("USDT", D("1"), T0, {})
    assert err.value.info.code == "margin_not_borrowed"


def test_a2_borrow_and_repay_commands_match_the_methods() -> None:
    # The same borrow as a command: 1,000 deposited, 1,000 borrowed at T0, level 2.0 at 1 USDT.
    acc = MarginAccount(CROSS_3).transfer_in("USDT", D("1000"), T0)
    out = apply_command(acc, MarginCommand(KIND_BORROW, T0, "USDT", D("1000"), {}))
    assert out.account.loans["USDT"].principal == D("1000")
    assert out.account.min_level == D("2")
    back = apply_command(out.account, MarginCommand(KIND_REPAY, T0 + H, "USDT", D("1000.10"), {}))
    assert back.liquidation is None
    assert back.account.loans == {}


def test_a2_unknown_command_kind_is_refused() -> None:
    with pytest.raises(DomainError):
        apply_command(MarginAccount(CROSS_3), MarginCommand("sell", T0))


def test_out_command_moves_collateral_and_checks_level() -> None:
    acc = cross({"BTC": D("2")}, {"USDT": Loan(D("60000"), D("30"), T0, 0)})
    with pytest.raises(DomainError):
        apply_command(acc, MarginCommand(KIND_OUT, T0, "BTC", D("1"), BTC50))


def test_rules_defaults_are_approximate_where_the_spec_says() -> None:
    rules = default_margin_rules()
    assert rules.approximate is True
    cross_3 = rules.tier(MarginMode.CROSS, 3)
    assert (cross_3.margin_call, cross_3.liquidation, cross_3.approximate) == (
        D("1.3"),
        D("1.1"),
        False,
    )
    assert rules.tier(MarginMode.ISOLATED, 3).approximate is True
    assert rules.tier(MarginMode.ISOLATED, 3).liquidation == D("1.18")


def test_rules_unknown_leverage_is_refused() -> None:
    with pytest.raises(DomainError) as err:
        default_margin_rules().tier(MarginMode.CROSS, 10)
    assert err.value.info.code == "margin_leverage_invalid"


def test_rules_liquidation_must_sit_below_the_call() -> None:
    bad = dict(DEFAULT_MARGIN_DATA)
    bad["tiers"] = {
        "CROSS": {"3": {"margin_call": "1.1", "liquidation": "1.2", "approximate": False}}
    }
    with pytest.raises(DomainError) as err:
        load_margin_rules(bad)
    assert err.value.info.location == "tiers.CROSS.3"


def test_rules_round_trip_through_the_file_shape() -> None:
    rules = default_margin_rules()
    assert parse_margin_rules(_as_text(margin_rules_to_data(rules))) == rules


def test_isolated_terms_need_a_usdt_pair() -> None:
    with pytest.raises(DomainError) as err:
        terms_for(
            MarginMode.ISOLATED,
            default_margin_rules().tier(MarginMode.ISOLATED, 3),
            default_margin_rules(),
            "BTCETH",
        )
    assert err.value.info.code == "margin_asset_not_allowed"


def _as_text(data: dict[str, object]) -> str:
    import json

    return json.dumps(data)
