"""F22 isolated-peak rule: is the best cell of a sweep backed by its neighbours?

A cell is a tuple of grid indices, one per swept parameter. Its neighbours are the cells whose
index differs by at most one on every axis (up to 8 in 2-D, 2 in 1-D). Cells with no value
(failed runs) are empty and never count as neighbours.

The peak is isolated when the best value is positive and either
- no neighbour has a value (nothing supports it), or
- the neighbours' mean is below half of the best, or
- no neighbour is positive (the best is the only positive cell around it).
"""

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

Cell = tuple[int, ...]


@dataclass(frozen=True)
class PeakCheck:
    fired: bool
    best: Cell
    best_value: float
    neighbours: dict[Cell, float]
    neighbour_mean: float | None


def neighbours_of(cell: Cell, shape: Sequence[int]) -> list[Cell]:
    """The cells around `cell` inside the grid, `cell` itself excluded."""
    ranges = [
        range(max(0, index - 1), min(size, index + 2))
        for index, size in zip(cell, shape, strict=True)
    ]
    return [found for found in itertools.product(*ranges) if found != cell]


def check_isolated_peak(
    values: Mapping[Cell, float | None], shape: Sequence[int]
) -> PeakCheck | None:
    """The peak check for the best valued cell, or None when no cell has a finite value."""
    valued = {
        cell: value for cell, value in values.items() if value is not None and math.isfinite(value)
    }
    if not valued:
        return None
    best = max(sorted(valued), key=lambda cell: valued[cell])
    best_value = valued[best]
    around = {cell: valued[cell] for cell in neighbours_of(best, shape) if cell in valued}
    if best_value <= 0:
        return PeakCheck(False, best, best_value, around, None)
    if not around:
        return PeakCheck(True, best, best_value, around, None)
    mean = sum(around.values()) / len(around)
    fired = mean < best_value / 2 or all(value <= 0 for value in around.values())
    return PeakCheck(fired, best, best_value, around, mean)
