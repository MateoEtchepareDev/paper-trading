"""F22 parameter grid: expand a sweep's grid and check it against the strategy's parameters.

A grid entry is a list of values or a `{from, to, step}` range. Types come from the declared
defaults (a strategy declares no ranges, so a value must be a finite number of the right type).
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from functools import reduce
from itertools import product
from operator import mul
from typing import cast

from papertrading.domain.errors import DomainError, ErrorInfo

MIN_COMBINATIONS = 2
MAX_COMBINATIONS = 200
RANGE_KEYS: set[str] = {"from", "to", "step"}


@dataclass(frozen=True)
class GridPlan:
    axes: dict[str, list[object]]
    combinations: list[dict[str, object]]


def _fail(code: str, location: str, message: str, hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(code=code, message=f"{location}: {message}", hint=hint, location=location)
    )


def expand_grid(grid: Mapping[str, object], declared: Mapping[str, object]) -> GridPlan:
    """Validate the grid against the declared defaults and list every combination.

    Raises DomainError with the field location (`grid.name` or `grid.name[i]`) of the first
    problem. The combination limit is checked before anything is expanded.
    """
    axes: dict[str, list[object]] = {}
    for name, spec in grid.items():
        location = f"grid.{name}"
        if name not in declared:
            raise _fail(
                "unknown_parameter",
                location,
                f"{name} is not a declared parameter of this strategy",
                f"declared parameters: {', '.join(declared) or 'none'}",
            )
        default = declared[name]
        if isinstance(spec, Mapping):
            axes[name] = _range_values(name, cast("Mapping[str, object]", spec), default)
        elif isinstance(spec, list | tuple):
            axes[name] = _list_values(name, cast("list[object]", spec), default)
        else:
            raise _fail(
                "invalid_grid",
                location,
                f"{name} must be a list of values or {{from, to, step}}",
                'for example [10, 20, 30] or {"from": 10, "to": 30, "step": 10}',
            )
        _refuse_duplicates(name, axes[name])
    return _plan(axes)


def _refuse_duplicates(name: str, values: list[object]) -> None:
    """A repeated value would run the same combination twice and count it twice in the sweep."""
    seen: list[object] = []
    for index, value in enumerate(values):
        if any(value == other and type(value) is type(other) for other in seen):
            raise _fail(
                "invalid_value",
                f"grid.{name}[{index}]",
                f"{name} lists {value!r} twice",
                "give each value once",
            )
        seen.append(value)


def _plan(axes: dict[str, list[object]]) -> GridPlan:
    total = reduce(mul, (len(values) for values in axes.values()), 1)
    if total > MAX_COMBINATIONS:
        raise _fail(
            "too_many_combinations",
            "grid",
            f"the grid has {total} combinations; the limit is {MAX_COMBINATIONS}",
            "narrow a range or drop a list value",
        )
    if total < MIN_COMBINATIONS:
        raise _fail(
            "too_few_combinations",
            "grid",
            f"the grid has {total} combination(s); a sweep needs at least {MIN_COMBINATIONS}",
            "sweep at least two values of one parameter, or run the backtest directly",
        )
    names = list(axes)
    combinations = [dict(zip(names, combo, strict=True)) for combo in product(*axes.values())]
    return GridPlan(axes, combinations)


def _kind(default: object) -> type | None:
    for kind in (bool, int, float, str):
        if isinstance(default, kind):
            return kind
    return None


def _typed(name: str, default: object, value: object, location: str) -> object:
    kind = _kind(default)
    if kind is None:
        raise _fail("invalid_value", location, f"{name} has a type a sweep cannot vary", "")
    if kind is bool:
        if not isinstance(value, bool):
            raise _fail("invalid_value", location, f"{name} must be true or false", "use a boolean")
        return value
    if kind is str:
        if not isinstance(value, str):
            raise _fail("invalid_value", location, f"{name} must be text", "use a string")
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _fail(
            "invalid_value",
            location,
            f"{name} must be a {'whole number' if kind is int else 'number'}",
            f"the declared default is {kind.__name__}, for example {default!r}",
        )
    if kind is int:
        if not isinstance(value, int):
            raise _fail("invalid_value", location, f"{name} must be a whole number", "no decimals")
        return value
    if not math.isfinite(value):
        raise _fail("invalid_value", location, f"{name} must be a finite number", "no inf or nan")
    return float(value)


def _list_values(
    name: str, spec: list[object] | tuple[object, ...], default: object
) -> list[object]:
    if not spec:
        raise _fail(
            "invalid_grid", f"grid.{name}", f"{name} has no values", "give at least one value"
        )
    return [
        _typed(name, default, value, f"grid.{name}[{index}]") for index, value in enumerate(spec)
    ]


def _range_values(name: str, spec: Mapping[str, object], default: object) -> list[object]:
    location = f"grid.{name}"
    hint = (
        'use {"from": 10, "to": 30, "step": 10}: from, then each step up to "to" '
        "(included when a step lands on it)"
    )
    if set(spec) != RANGE_KEYS:
        raise _fail("invalid_range", location, f"{name} range needs from, to and step", hint)
    kind = _kind(default)
    if kind not in (int, float):
        raise _fail("invalid_range", location, f"{name} is not a number", "give a list instead")
    bounds = {key: spec[key] for key in RANGE_KEYS}
    for key, value in bounds.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise _fail("invalid_range", location, f"{name} {key} must be a number", hint)
        if not math.isfinite(value):
            raise _fail("invalid_range", location, f"{name} {key} must be finite", hint)
        if kind is int and not isinstance(value, int):
            raise _fail("invalid_range", location, f"{name} {key} must be a whole number", hint)
    low, high, step = (Decimal(repr(bounds[key])) for key in ("from", "to", "step"))
    if step <= 0:
        raise _fail("invalid_range", location, f"{name} step must be above 0", hint)
    if low > high:
        raise _fail("invalid_range", location, f"{name} from must not be above to", hint)
    count = int((high - low) / step) + 1
    if count > MAX_COMBINATIONS:
        raise _fail(
            "too_many_combinations",
            "grid",
            f"{name} alone has {count} values; the limit is {MAX_COMBINATIONS} combinations",
            "use a larger step",
        )
    values = [low + index * step for index in range(count)]
    if kind is int:
        return [int(value) for value in values]
    return [float(value) for value in values]
