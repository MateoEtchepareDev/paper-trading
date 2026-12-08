"""F22 AC1 (grid part): the grid is expanded and checked against the declared parameters.

Declared defaults: qty=1 (int), ext=2 (int), rate=0.5 (float), mode="fast" (str), on=True (bool).
Expected values are written out by hand in each assertion."""

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.sweep.grid import MAX_COMBINATIONS, expand_grid

DECLARED: dict[str, object] = {"qty": 1, "ext": 2, "rate": 0.5, "mode": "fast", "on": True}


def error_of(grid: dict[str, object]) -> tuple[str, str | None]:
    with pytest.raises(DomainError) as caught:
        expand_grid(grid, DECLARED)
    return caught.value.info.code, caught.value.info.location


def test_range_is_inclusive_in_steps() -> None:
    # 10, 20, 30 from {from: 10, to: 30, step: 10}; 2 x 3 = 6 combinations.
    plan = expand_grid({"qty": {"from": 10, "to": 30, "step": 10}, "ext": [1, 2]}, DECLARED)
    assert plan.axes["qty"] == [10, 20, 30]
    assert len(plan.combinations) == 6
    assert plan.combinations[0] == {"qty": 10, "ext": 1}
    assert plan.combinations[-1] == {"qty": 30, "ext": 2}


def test_range_stops_before_to_when_the_step_does_not_fit() -> None:
    # 1, 4, 7 (10 is past to=9).
    plan = expand_grid({"qty": {"from": 1, "to": 9, "step": 3}, "ext": [1, 2]}, DECLARED)
    assert plan.axes["qty"] == [1, 4, 7]


def test_float_range_uses_decimal_steps() -> None:
    # 0.1, 0.2, 0.3 exactly, not 0.30000000000000004.
    plan = expand_grid({"rate": {"from": 0.1, "to": 0.3, "step": 0.1}, "ext": [1, 2]}, DECLARED)
    assert plan.axes["rate"] == [0.1, 0.2, 0.3]


def test_bool_and_str_lists_are_typed() -> None:
    plan = expand_grid({"on": [True, False], "mode": ["fast", "slow"]}, DECLARED)
    assert len(plan.combinations) == 4


@pytest.mark.parametrize(
    ("grid", "code", "location"),
    [
        ({"nope": [1, 2]}, "unknown_parameter", "grid.nope"),
        ({"qty": [1, 2.5]}, "invalid_value", "grid.qty[1]"),
        ({"qty": [1, "2"]}, "invalid_value", "grid.qty[1]"),
        ({"qty": [1, True]}, "invalid_value", "grid.qty[1]"),
        ({"ext": [1, 2], "mode": [1, 2]}, "invalid_value", "grid.mode[0]"),
        ({"rate": [0.5, float("inf")]}, "invalid_value", "grid.rate[1]"),
        ({"qty": [1, 2], "ext": 5}, "invalid_grid", "grid.ext"),
        ({"qty": {"from": 3, "to": 1, "step": 1}, "ext": [1, 2]}, "invalid_range", "grid.qty"),
        ({"qty": {"from": 1, "to": 3, "step": 0}, "ext": [1, 2]}, "invalid_range", "grid.qty"),
        ({"qty": {"from": 1, "to": 3}, "ext": [1, 2]}, "invalid_range", "grid.qty"),
        ({"qty": {"from": 1.5, "to": 3, "step": 1}, "ext": [1, 2]}, "invalid_range", "grid.qty"),
        ({"qty": [], "ext": [1, 2]}, "invalid_grid", "grid.qty"),
        ({"qty": [1]}, "too_few_combinations", "grid"),
        ({"qty": [1, 2], "ext": [1, 2]}, None, None),  # 4 combinations: valid, see below
    ],
)
def test_field_errors_name_the_location(
    grid: dict[str, object], code: str, location: str | None
) -> None:
    if code is None:
        assert len(expand_grid(grid, DECLARED).combinations) == 4
        return
    assert error_of(grid) == (code, location)


def test_201_combinations_are_refused_and_200_are_accepted() -> None:
    # 201 values of ext alone: one over the limit of 200.
    assert error_of({"ext": {"from": 1, "to": 201, "step": 1}}) == ("too_many_combinations", "grid")
    # 200 values: 1..200 of ext, exactly the limit.
    plan = expand_grid({"ext": {"from": 1, "to": 200, "step": 1}}, DECLARED)
    assert len(plan.combinations) == MAX_COMBINATIONS == 200


def test_product_over_the_limit_is_refused() -> None:
    # 15 x 14 = 210 combinations, each axis under the limit.
    grid: dict[str, object] = {
        "qty": {"from": 1, "to": 15, "step": 1},
        "ext": {"from": 1, "to": 14, "step": 1},
    }
    assert error_of(grid) == ("too_many_combinations", "grid")


def test_unsupported_default_type_is_refused_as_a_value_error() -> None:
    with pytest.raises(DomainError) as caught:
        expand_grid({"weights": [1, 2]}, {"weights": [1, 2]})
    assert caught.value.info.code == "invalid_value"
    assert caught.value.info.location == "grid.weights[0]"
