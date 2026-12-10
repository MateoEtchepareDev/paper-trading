"""F21 AC1: every Binance range and default is enforced with field errors and hints, and the
reserved bot names cannot be written through save_strategy."""

import pytest

from papertrading.application.strategies import reject_reserved, validate_name
from papertrading.bots.params import (
    RESERVED_NAMES,
    BotParamsError,
    specs_for,
    validate_bot_params,
)
from papertrading.domain.errors import DomainError

DCA_BASE = {"base_order": 100, "dca_order": 50}
REBALANCE_BASE = {
    "investment": 1000,
    "coins": [
        {"coin": "BTC", "allocation": 50},
        {"coin": "ETH", "allocation": 30},
        {"coin": "BNB", "allocation": 20},
    ],
}


def _fields(bot: str, raw: dict[str, object]) -> list[str]:
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params(bot, raw)
    return [error.field for error in caught.value.errors]


def test_ac1_dca_deviation_and_defaults_are_enforced() -> None:
    # Price deviation 0.1 to 15 (the default is 1); 0.09 and 15.1 are out.
    assert _fields("dca", {**DCA_BASE, "price_deviation": 0.09}) == ["price_deviation"]
    assert _fields("dca", {**DCA_BASE, "price_deviation": 15.1}) == ["price_deviation"]
    values = validate_bot_params("dca", DCA_BASE)
    assert values["price_deviation"] == 1
    assert values["cooldown_s"] == 60
    assert values["take_profit_type"] == "fixed"


def test_ac1_dca_trailing_needs_a_trailing_percentage() -> None:
    assert _fields("dca", {**DCA_BASE, "take_profit_type": "trailing"}) == ["trailing_pct"]


def test_ac1_rebalance_coin_count_and_allocation_sum_are_enforced() -> None:
    # 2 to 10 coins: 11 coins is out. The allocations must sum to exactly 100: 99 is out.
    eleven = [{"coin": f"C{i}", "allocation": 9} for i in range(11)]
    assert _fields("rebalance", {**REBALANCE_BASE, "coins": eleven}) == ["coins"]
    short = [
        {"coin": "BTC", "allocation": 50},
        {"coin": "ETH", "allocation": 29},
        {"coin": "BNB", "allocation": 20},
    ]
    assert _fields("rebalance", {**REBALANCE_BASE, "coins": short}) == ["coins"]


def test_ac1_rebalance_threshold_must_be_one_of_the_binance_values() -> None:
    # 3 is not one of 0.5, 1, 2, 5, 10, 20, 30, 50.
    assert _fields("rebalance", {**REBALANCE_BASE, "threshold": "3"}) == ["threshold"]
    values = validate_bot_params("rebalance", REBALANCE_BASE)
    assert values["threshold"] == "5"
    assert values["interval"] == "1d"


def test_ac1_rebalance_time_interval_must_be_one_of_the_binance_values() -> None:
    assert _fields("rebalance", {**REBALANCE_BASE, "interval": "2d"}) == ["interval"]


def test_ac1_all_problems_are_reported_together_with_hints() -> None:
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params("grid", {"investment": -1, "lower_price": 5, "grids": 1, "x": 1})
    error = caught.value
    assert [e.field for e in error.errors] == ["x", "investment", "upper_price", "grids"]
    assert all(e.hint for e in error.errors)
    assert error.info.code == "bot_params"
    assert set(error.info.details) == {"x", "investment", "grids", "upper_price"}


def test_ac1_grid_trigger_and_stop_are_checked_against_the_range() -> None:
    base = {"investment": 300, "lower_price": 90, "upper_price": 110}
    assert _fields("grid", {**base, "trigger_price": 120}) == ["trigger_price"]
    assert _fields("grid", {**base, "stop_loss": 95}) == ["stop_loss"]
    assert _fields("grid", {**base, "take_profit": 105}) == ["take_profit"]


def test_ac1_every_bot_has_its_binance_settings() -> None:
    assert {s.name for s in specs_for("grid")} >= {
        "investment",
        "grids",
        "mode",
        "trigger_price",
        "stop_loss",
        "take_profit",
        "sell_base_on_stop",
    }
    assert {s.name for s in specs_for("dca")} >= {
        "base_order",
        "dca_order",
        "price_deviation",
        "max_dca_orders",
        "deviation_multiplier",
        "dca_size_multiplier",
        "take_profit",
        "take_profit_type",
        "cooldown_s",
    }
    assert {s.name for s in specs_for("rebalance")} >= {
        "coins",
        "trigger_type",
        "threshold",
        "interval",
        "sell_all_on_stop",
    }


def test_ac1_unknown_bot_is_a_domain_error() -> None:
    with pytest.raises(DomainError) as caught:
        specs_for("futures")
    assert caught.value.info.code == "unknown_bot"


def test_ac1_reserved_names_are_readable_but_not_writable() -> None:
    assert set(RESERVED_NAMES) == {
        "bot.grid",
        "bot.dca",
        "bot.rebalance",
        "bot.futures_grid",
        "bot.funding_arb",
    }
    validate_name("bot.grid")  # a reference such as bot.grid@2 is accepted
    with pytest.raises(DomainError) as caught:
        reject_reserved("bot.grid")
    assert caught.value.info.code == "invalid_request"
    reject_reserved("my-grid")  # ordinary names pass
