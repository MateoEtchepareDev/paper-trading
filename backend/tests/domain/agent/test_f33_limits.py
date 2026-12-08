"""F33 supervisor rules, pure: the child start and stop checks at their boundaries, the parameter
ranges, the supervisor limits and the journal actions of a supervisor."""

from decimal import Decimal

import pytest

from papertrading.domain.agent.journal import check_decision
from papertrading.domain.agent.limits import (
    Allowed,
    ChildFacts,
    ParamRange,
    SupervisorLimits,
    check_child_start,
    check_child_stop,
    parse_range,
    supervisor_limits,
)
from papertrading.domain.errors import DomainError

D = Decimal
HOUR = 3_600_000
LIMITS = SupervisorLimits()
ALLOWED = Allowed(
    name="trend",
    version=2,
    ranges={
        "fast": ParamRange(low=D(5), high=D(20)),
        "kind": ParamRange(choices=("ema", "sma")),
    },
    summary={"return_pct": "12.00"},
)


def facts(**overrides: object) -> ChildFacts:
    values: dict[str, object] = {
        "session_symbols": ("BTCUSDT",),
        "symbol": "BTCUSDT",
        "base": None,
        "quote": D(100),
        "free": D(300),
        "running": 0,
        "starts_today": 0,
        "allowed": ALLOWED,
        "name": "trend",
        "version": 2,
        "params": {"fast": 10},
    }
    values.update(overrides)
    return ChildFacts(**values)  # pyright: ignore[reportArgumentType]


def limit_of(refusal: object) -> str | None:
    return None if refusal is None else refusal.limit  # pyright: ignore[reportAttributeAccessIssue]


def test_a_valid_child_start_passes() -> None:
    assert check_child_start(LIMITS, facts()) is None


def test_a_strategy_that_is_not_allowed_is_refused() -> None:
    assert limit_of(check_child_start(LIMITS, facts(allowed=None, name="mean"))) == "strategy"


def test_another_version_of_an_allowed_name_is_refused() -> None:
    assert limit_of(check_child_start(LIMITS, facts(allowed=None, version=3))) == "strategy"


def test_a_parameter_outside_its_range_is_refused() -> None:
    assert limit_of(check_child_start(LIMITS, facts(params={"fast": 25}))) == "params"


def test_a_parameter_without_a_range_is_refused() -> None:
    assert limit_of(check_child_start(LIMITS, facts(params={"slow": 3}))) == "params"


def test_a_choice_parameter_takes_only_its_choices() -> None:
    assert check_child_start(LIMITS, facts(params={"kind": "ema"})) is None
    assert limit_of(check_child_start(LIMITS, facts(params={"kind": "wma"}))) == "params"


def test_a_symbol_outside_the_session_is_refused() -> None:
    assert limit_of(check_child_start(LIMITS, facts(symbol="ETHUSDT"))) == "symbols"


def test_base_funding_is_refused_and_zero_base_is_not() -> None:
    assert limit_of(check_child_start(LIMITS, facts(base=D(1)))) == "base_funding"
    assert check_child_start(LIMITS, facts(base=D(0))) is None


def test_quote_above_the_free_balance_is_refused_at_the_balance_it_passes() -> None:
    assert limit_of(check_child_start(LIMITS, facts(quote=D("300.01")))) == "free_balance"
    assert check_child_start(LIMITS, facts(quote=D(300))) is None


def test_max_children_counts_the_running_children() -> None:
    assert limit_of(check_child_start(LIMITS, facts(running=2))) == "max_children"
    assert check_child_start(LIMITS, facts(running=1)) is None


def test_max_starts_per_day_is_a_rolling_count() -> None:
    assert limit_of(check_child_start(LIMITS, facts(starts_today=4))) == "max_starts_per_day"
    assert check_child_start(LIMITS, facts(starts_today=3)) is None


def test_the_strategy_is_checked_before_the_rest() -> None:
    refusal = check_child_start(LIMITS, facts(allowed=None, symbol="ETHUSDT", params={"x": 1}))
    assert limit_of(refusal) == "strategy"


def test_a_child_is_stopped_only_after_min_run_hours_at_the_mark() -> None:
    started = 1_000 * HOUR
    just_before = started + 4 * HOUR - 1_000
    assert limit_of(check_child_stop(LIMITS, started, just_before, risk_stop=False)) == (
        "min_run_hours"
    )
    assert check_child_stop(LIMITS, started, started + 4 * HOUR, risk_stop=False) is None


def test_a_risk_stop_is_never_held_back_by_the_minimum_run() -> None:
    assert check_child_stop(LIMITS, 0, 1_000, risk_stop=True) is None


def test_supervisor_limits_have_their_ranges() -> None:
    assert supervisor_limits() == SupervisorLimits(4, 4, 2)
    for kwargs in ({"min_run_hours": 0}, {"min_run_hours": 25}, {"max_starts_per_day": 0}):
        with pytest.raises(DomainError):
            supervisor_limits(**kwargs)
    with pytest.raises(DomainError):
        supervisor_limits(max_children=6)
    assert supervisor_limits(max_children=5).max_children == 5


def test_a_number_range_and_a_choice_list_are_parsed() -> None:
    number = parse_range("fast", {"min": 5, "max": 20})
    assert (number.low, number.high) == (D(5), D(20))
    assert parse_range("kind", ["ema", "sma"]).choices == ("ema", "sma")


@pytest.mark.parametrize(
    "raw",
    [{"min": 5}, {"min": 9, "max": 1}, {"min": "x", "max": 2}, 3, []],
)
def test_a_bad_range_is_refused_with_the_parameter_name(raw: object) -> None:
    with pytest.raises(DomainError) as info:
        parse_range("fast", raw)
    assert info.value.info.location == "fast"


def test_a_supervisor_journals_its_own_actions_only() -> None:
    for action in ("start", "stop", "switch", "retune", "hold"):
        data = check_decision(action, "Trend holds.", None, None, None, None, None, "supervise")
        assert data.action == action
    with pytest.raises(DomainError):
        check_decision("buy", "Buy.", None, None, None, None, None, "supervise")
    with pytest.raises(DomainError):
        check_decision("switch", "Switch.", None, None, None, None, None, "trade")


def test_a_child_quote_below_the_minimum_order_value_is_refused() -> None:
    """Lead (F33 AC8 run 2): the model started children with 0.001 and 0.1 USDT; they never
    traded. A quote below the symbol's minimum order value is refused, at the mark it passes."""
    tiny = check_child_start(LIMITS, facts(quote=D("0.001"), min_quote=D(5)))
    assert limit_of(tiny) == "min_quote"
    assert "free balance 300" in tiny.hint  # pyright: ignore[reportOptionalMemberAccess]
    assert check_child_start(LIMITS, facts(quote=D(5), min_quote=D(5))) is None
