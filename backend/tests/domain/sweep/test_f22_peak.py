"""F22 AC4 (rule part): the isolated-peak check on hand-built grids.

Neighbours: up to 8 in 2-D, 2 in 1-D. The peak is isolated when the best is positive and the
neighbours' mean is below half of the best, or no neighbour is positive, or there is no neighbour
with a value."""

import math

from papertrading.domain.sweep.peak import check_isolated_peak, neighbours_of


def test_one_spike_in_a_2d_grid_fires() -> None:
    # 3 x 3 grid. The best is 10 at (1, 1). Its 8 neighbours are 1, so the mean is 1 < 5.
    cells = {(i, j): 1.0 for i in range(3) for j in range(3)}
    cells[(1, 1)] = 10.0
    check = check_isolated_peak(cells, (3, 3))
    assert check is not None
    assert check.fired
    assert check.best == (1, 1)
    assert len(check.neighbours) == 8
    assert check.neighbour_mean == 1.0


def test_smooth_hill_does_not_fire() -> None:
    # Values i + j + 1 on a 3 x 3 grid: the best is 5 at (2, 2). Its neighbours are
    # (1,1)=3, (1,2)=4, (2,1)=4 (the rest are outside), mean 11/3 = 3.67 >= 2.5.
    cells = {(i, j): float(i + j + 1) for i in range(3) for j in range(3)}
    check = check_isolated_peak(cells, (3, 3))
    assert check is not None
    assert not check.fired
    assert check.best == (2, 2)
    assert check.neighbours == {(1, 1): 3.0, (1, 2): 4.0, (2, 1): 4.0}
    assert math.isclose(check.neighbour_mean or 0.0, 11 / 3)


def test_1d_spike_fires_and_1d_step_does_not() -> None:
    # [1, 1, 10]: the neighbour of 10 is 1, mean 1 < 5 -> fires.
    assert check_isolated_peak({(0,): 1.0, (1,): 1.0, (2,): 10.0}, (3,)).fired  # type: ignore[union-attr]
    # [1, 2, 3]: the neighbour of 3 is 2, mean 2 >= 1.5 -> no warning.
    assert not check_isolated_peak({(0,): 1.0, (1,): 2.0, (2,): 3.0}, (3,)).fired  # type: ignore[union-attr]


def test_best_is_the_only_positive_cell_among_its_neighbours() -> None:
    # Best 1 at index 1, neighbours -1 and 0: mean -0.5 < 0.5 -> fires by the mean already, and
    # no neighbour is positive, which is the second rule.
    check = check_isolated_peak({(0,): -1.0, (1,): 1.0, (2,): 0.0}, (3,))
    assert check is not None and check.fired


def test_failed_cells_are_not_neighbours() -> None:
    # The neighbour of 10 is None (failed), so only the other neighbour, 2, counts: mean 2 < 5.
    check = check_isolated_peak({(0,): 2.0, (1,): 10.0, (2,): None}, (3,))
    assert check is not None and check.fired
    assert check.neighbours == {(0,): 2.0}


def test_a_best_with_no_valued_neighbour_fires() -> None:
    check = check_isolated_peak({(0,): None, (1,): 3.0, (2,): None}, (3,))
    assert check is not None and check.fired
    assert check.neighbour_mean is None


def test_non_positive_best_never_fires() -> None:
    cells = {(0,): -1.0, (1,): -2.0, (2,): -3.0}
    check = check_isolated_peak(cells, (3,))
    assert check is not None and not check.fired


def test_no_finite_value_gives_no_check() -> None:
    assert check_isolated_peak({(0,): None, (1,): float("nan")}, (2,)) is None


def test_neighbours_are_clipped_to_the_grid() -> None:
    assert sorted(neighbours_of((0, 0), (3, 3))) == [(0, 1), (1, 0), (1, 1)]
    assert len(neighbours_of((1, 1), (3, 3))) == 8
    assert neighbours_of((1,), (3,)) == [(0,), (2,)]
