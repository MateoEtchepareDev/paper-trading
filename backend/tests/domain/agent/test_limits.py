"""F31 limits as pure domain policy: each limit passes at its boundary and refuses just past it."""

from dataclasses import replace
from decimal import Decimal

import pytest

from papertrading.domain.agent.limits import (
    Facts,
    Limits,
    OrderIntent,
    check_order,
    daily_loss_floor,
    daily_loss_hit,
    hits_pause,
    loosen,
    tighten,
    total_loss_hit,
)
from papertrading.domain.errors import DomainError

D = Decimal
NOW = 1_700_000_000_000


def facts(**changes: object) -> Facts:
    base = Facts(
        now=NOW,
        symbols=("BTCUSDT",),
        budget=D("200"),
        position_value=D("0"),
        orders_last_hour=0,
        last_order_time=None,
        open_orders=0,
        last_price=D("100"),
        fresh=True,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def intent(notional: str = "50", price: str | None = "100", **changes: object) -> OrderIntent:
    base = OrderIntent("BTCUSDT", "BUY", "LIMIT", D(notional), None if price is None else D(price))
    return replace(base, **changes)  # type: ignore[arg-type]


LIMITS = Limits()


def test_a_normal_order_passes() -> None:
    assert check_order(LIMITS, intent(), facts()) is None


def test_order_size_passes_at_30_percent_and_refuses_just_past_it() -> None:
    assert check_order(LIMITS, intent("60"), facts()) is None
    refusal = check_order(LIMITS, intent("60.01"), facts())
    assert refusal is not None
    assert refusal.code == "agent_limit"
    assert refusal.limit == "max_order_pct"
    assert refusal.hint


def test_position_size_counts_the_buy_and_passes_at_60_percent() -> None:
    assert check_order(LIMITS, intent("60"), facts(position_value=D("60"))) is None
    refusal = check_order(LIMITS, intent("60"), facts(position_value=D("60.01")))
    assert refusal is not None
    assert refusal.limit == "max_position_pct"


def test_a_sell_is_not_checked_against_the_position_limit() -> None:
    sell = replace(intent("60"), side="SELL")
    assert check_order(LIMITS, sell, facts(position_value=D("500"))) is None


def test_orders_per_hour_passes_at_six_and_refuses_the_seventh() -> None:
    assert check_order(LIMITS, intent(), facts(orders_last_hour=5)) is None
    refusal = check_order(LIMITS, intent(), facts(orders_last_hour=6))
    assert refusal is not None
    assert refusal.limit == "orders_per_hour"


def test_minimum_gap_passes_at_60_seconds_and_refuses_just_inside_it() -> None:
    assert check_order(LIMITS, intent(), facts(last_order_time=NOW - 60_000)) is None
    refusal = check_order(LIMITS, intent(), facts(last_order_time=NOW - 59_999))
    assert refusal is not None
    assert refusal.limit == "min_gap_s"


def test_open_orders_pass_at_five_and_refuse_the_sixth() -> None:
    assert check_order(LIMITS, intent(), facts(open_orders=4)) is None
    refusal = check_order(LIMITS, intent(), facts(open_orders=5))
    assert refusal is not None
    assert refusal.limit == "max_open_orders"


def test_price_band_passes_at_5_percent_and_refuses_just_past_it() -> None:
    assert check_order(LIMITS, intent(price="105"), facts()) is None
    refusal = check_order(LIMITS, intent(price="105.01"), facts())
    assert refusal is not None
    assert refusal.limit == "price_band_pct"


def test_a_symbol_outside_the_session_is_refused() -> None:
    refusal = check_order(LIMITS, replace(intent(), symbol="ETHUSDT"), facts())
    assert refusal is not None
    assert refusal.limit == "symbols"


def test_an_order_type_outside_the_list_is_refused() -> None:
    limits = replace(LIMITS, order_types=frozenset({"LIMIT"}))
    refusal = check_order(limits, replace(intent(), order_type="MARKET"), facts())
    assert refusal is not None
    assert refusal.limit == "order_types"


def test_stale_data_refuses_the_order() -> None:
    refusal = check_order(LIMITS, intent(), facts(fresh=False))
    assert refusal is not None


def test_refusal_builds_a_domain_error_with_the_numbers() -> None:
    refusal = check_order(LIMITS, intent("61"), facts())
    assert refusal is not None
    error = refusal.error()
    assert isinstance(error, DomainError)
    assert error.info.code == "agent_limit"
    assert error.info.details is not None
    assert error.info.details["limit"] == "max_order_pct"


def test_daily_loss_is_hit_at_the_percentage_and_not_before() -> None:
    limits = replace(LIMITS, daily_loss_pct=D("3"))
    assert daily_loss_floor(limits, D("200")) == D("194")
    assert not daily_loss_hit(limits, D("200"), D("194.01"))
    assert daily_loss_hit(limits, D("200"), D("194"))


def test_total_loss_is_hit_at_the_percentage_and_not_before() -> None:
    assert not total_loss_hit(LIMITS, D("200"), D("160.01"))
    assert total_loss_hit(LIMITS, D("200"), D("160"))


def test_five_refusals_in_an_hour_pause_and_four_do_not() -> None:
    assert not hits_pause(LIMITS, 4)
    assert hits_pause(LIMITS, 5)


def test_the_llm_may_only_tighten() -> None:
    tighter = tighten(LIMITS, {"max_order_pct": "10"})
    assert tighter.max_order_pct == D("10")
    with pytest.raises(DomainError):
        tighten(LIMITS, {"max_order_pct": "50"})
    with pytest.raises(DomainError):
        tighten(LIMITS, {"min_gap_s": "1"})


def test_the_person_may_loosen() -> None:
    looser = loosen(LIMITS, {"max_order_pct": "50"})
    assert looser.max_order_pct == D("50")
