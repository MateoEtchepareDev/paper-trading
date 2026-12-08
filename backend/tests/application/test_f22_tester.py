"""F22 tester: edge cases the builder's tests do not cover.

Hand values are in the comments. The fixture (f22_support) returns qty * ext / 10 percent on the
hill path, and the combination (qty=2, ext=7) fails. Strict xfail marks a product bug, with the
reason beside it.
"""

import asyncio
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from application.f22_support import CODE, END, START, build_rig
from papertrading.application.runs import BacktestRequest, RunStatus
from papertrading.application.sweeps import SweepRequest
from papertrading.domain.errors import DomainError
from papertrading.domain.sweep.grid import MAX_COMBINATIONS, expand_grid
from papertrading.domain.sweep.peak import check_isolated_peak

GRID_3X4: dict[str, Any] = {"qty": [1, 2, 3], "ext": [2, 5, 7, 11]}


def base(params: dict[str, Any] | None = None) -> BacktestRequest:
    return BacktestRequest(
        code=CODE,
        symbol="BTCUSDT",
        timeframe="1h",
        start=START,
        end=END,
        initial_quote=Decimal("10000"),
        slippage_bps=Decimal("0"),
        seed=0,
        params=params or {},
    )


def sweep(grid: dict[str, Any]) -> SweepRequest:
    return SweepRequest(base=base(), grid=grid)


async def until(condition: Callable[[], bool], limit: int = 500) -> None:
    # Sleeps for real time: the runs use worker threads for the database, so yielding alone
    # does not let them progress.
    for _ in range(limit):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the condition was not reached")


async def run_to_end(rig: Any, req: SweepRequest) -> Any:
    row = await rig.sweeps.start(req)
    await rig.sweeps.wait(row.sweep_id)
    return await rig.sweeps.row(row.sweep_id)


def error_of(grid: dict[str, Any], declared: dict[str, object]) -> Any:
    with pytest.raises(DomainError) as caught:
        expand_grid(grid, declared)
    return caught.value.info


# 1. Attempts


async def test_plain_run_then_overlapping_sweep_counts_the_shared_combination(
    tmp_path: Path,
) -> None:
    # Hand count: 1 plain run (qty=2, ext=5). The 3 x 4 sweep has 12 combinations, one of them
    # (qty=2, ext=5) with the same code, params, data and settings: the total is 1 + 12 - 1 = 12.
    rig = build_rig(tmp_path / "db.sqlite")
    plain = await rig.backtests.execute(base({"qty": 2, "ext": 5}))
    assert plain.status is RunStatus.DONE
    assert rig.attempts() == 1
    row = await run_to_end(rig, sweep(GRID_3X4))
    assert rig.attempts() == 12
    assert row.attempts == 12


async def test_plain_run_after_sweep_adds_nothing(tmp_path: Path) -> None:
    # The sweep already counted (qty=1, ext=2); running it by hand again is the same attempt.
    rig = build_rig(tmp_path / "db.sqlite")
    await run_to_end(rig, sweep(GRID_3X4))
    assert rig.attempts() == 12
    await rig.backtests.execute(base({"qty": 1, "ext": 2}))
    assert rig.attempts() == 12


async def test_attempts_are_recorded_while_every_job_is_blocked(tmp_path: Path) -> None:
    # Gate closed: no backtest has entered the sandbox, yet the 12 attempts are already counted.
    gate = asyncio.Event()
    rig = build_rig(tmp_path / "db.sqlite", gate=gate)
    row = await rig.sweeps.start(sweep(GRID_3X4))
    await until(lambda: rig.sandbox.waiting == 4)
    assert rig.attempts() == 12
    assert rig.sandbox.active() == 0
    gate.set()
    await rig.sweeps.wait(row.sweep_id)
    assert rig.attempts() == 12


async def test_duplicate_values_in_a_list_are_refused_before_any_attempt(tmp_path: Path) -> None:
    # qty [1, 1, 2] would run qty=1 twice and count it twice. Lead fix: refused at grid.qty[1],
    # and nothing is recorded.
    rig = build_rig(tmp_path / "db.sqlite")
    with pytest.raises(DomainError) as caught:
        await rig.sweeps.start(sweep({"qty": [1, 1, 2], "ext": [2, 5]}))
    assert caught.value.info.location == "grid.qty[1]"
    assert rig.attempts() == 0


# 2. Grid edges


def test_float_step_0_1_gives_exact_values_and_keeps_the_endpoint() -> None:
    # count = int((1 - 0) / 0.1) + 1 = 11; the decimal arithmetic avoids 0.30000000000000004.
    plan = expand_grid({"x": {"from": 0, "to": 1, "step": 0.1}}, {"x": 1.0})
    assert plan.axes["x"] == [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
    assert len(plan.combinations) == 11


def test_float_range_from_0_1_to_0_7_step_0_2() -> None:
    # 0.1, 0.3, 0.5, 0.7: count = int(0.6 / 0.2) + 1 = 4.
    plan = expand_grid({"x": {"from": 0.1, "to": 0.7, "step": 0.2}}, {"x": 1.0})
    assert plan.axes["x"] == [0.1, 0.3, 0.5, 0.7]


def test_range_whose_step_does_not_reach_to_stops_before_it() -> None:
    # 0, 0.3, 0.6, 0.9: the endpoint 1 is not on the grid. The hint says "from and to are
    # included", which is not true here; the values themselves are right.
    plan = expand_grid({"x": {"from": 0, "to": 1, "step": 0.3}}, {"x": 1.0})
    assert plan.axes["x"] == [0.0, 0.3, 0.6, 0.9]


def test_descending_range_is_a_field_error_at_the_parameter() -> None:
    info = error_of({"x": {"from": 5, "to": 1, "step": 1}}, {"x": 1})
    assert info.code == "invalid_range"
    assert info.location == "grid.x"


def test_range_with_from_equal_to_is_one_value_and_too_few() -> None:
    info = error_of({"x": {"from": 2, "to": 2, "step": 1}}, {"x": 1})
    assert info.code == "too_few_combinations"


def test_zero_or_negative_step_is_refused() -> None:
    assert error_of({"x": {"from": 1, "to": 5, "step": 0}}, {"x": 1}).location == "grid.x"
    assert error_of({"x": {"from": 1, "to": 5, "step": -1}}, {"x": 1}).location == "grid.x"


def test_list_with_duplicates_is_refused_at_the_repeat() -> None:
    info = error_of({"x": [1, 2, 1], "y": [1, 2]}, {"x": 1, "y": 1})
    assert info.location == "grid.x[2]"
    # 1 and 1.0 for a float parameter are the same value once typed.
    assert error_of({"x": [1.0, 1], "y": [1, 2]}, {"x": 1.0, "y": 1}).location == "grid.x[1]"


def test_exactly_200_combinations_across_three_parameters_is_allowed() -> None:
    # 2 * 100 * 1 = 200.
    grid = {"a": [1, 2], "b": list(range(100)), "c": [1]}
    plan = expand_grid(grid, {"a": 1, "b": 1, "c": 1})
    assert len(plan.combinations) == MAX_COMBINATIONS == 200


def test_201_combinations_across_three_parameters_is_refused_at_grid() -> None:
    # 3 * 67 * 1 = 201.
    grid = {"a": [1, 2, 3], "b": list(range(67)), "c": [1]}
    info = error_of(grid, {"a": 1, "b": 1, "c": 1})
    assert info.code == "too_many_combinations"
    assert info.location == "grid"


def test_range_of_200_values_is_allowed_and_201_is_refused() -> None:
    ok = expand_grid({"a": {"from": 1, "to": 200, "step": 1}}, {"a": 1})
    assert len(ok.combinations) == 200
    info = error_of({"a": {"from": 1, "to": 201, "step": 1}}, {"a": 1})
    assert info.code == "too_many_combinations"


def test_bool_parameter_takes_true_and_false_and_refuses_ints() -> None:
    plan = expand_grid({"flag": [True, False]}, {"flag": True})
    assert plan.axes["flag"] == [True, False]
    info = error_of({"flag": [1, 0]}, {"flag": True})
    assert (info.code, info.location) == ("invalid_value", "grid.flag[0]")


def test_bool_parameter_refuses_a_range() -> None:
    info = error_of({"flag": {"from": 0, "to": 1, "step": 1}}, {"flag": True})
    assert (info.code, info.location) == ("invalid_range", "grid.flag")


def test_string_parameter_takes_text_and_refuses_numbers() -> None:
    plan = expand_grid({"mode": ["a", "b"]}, {"mode": "a"})
    assert plan.axes["mode"] == ["a", "b"]
    info = error_of({"mode": ["a", 1]}, {"mode": "a"})
    assert (info.code, info.location) == ("invalid_value", "grid.mode[1]")


def test_int_parameter_refuses_bool_and_fraction_values() -> None:
    assert error_of({"n": [True, 2]}, {"n": 1}).location == "grid.n[0]"
    assert error_of({"n": [1, 2.5]}, {"n": 1}).location == "grid.n[1]"


def test_float_parameter_refuses_nan() -> None:
    info = error_of({"x": [1.0, float("nan")]}, {"x": 1.0})
    assert (info.code, info.location) == ("invalid_value", "grid.x[1]")


# 3. Cancel


async def test_cancel_with_every_run_already_started_reports_cancelled(tmp_path: Path) -> None:
    # Two combinations fit in the 4 workers, so both start before the cancel. Nothing is skipped,
    # yet the person pressed cancel: the status should say so.
    gate = asyncio.Event()
    rig = build_rig(tmp_path / "db.sqlite", gate=gate)
    row = await rig.sweeps.start(sweep({"qty": [1, 2]}))
    await until(lambda: rig.sandbox.waiting == 2)
    cancel = asyncio.ensure_future(rig.sweeps.cancel(row.sweep_id))
    await asyncio.sleep(0)
    gate.set()
    cancelled = await cancel
    assert cancelled.status == "cancelled"


async def test_cancelled_sweep_rerun_runs_every_combination_and_counts_nothing_new(
    tmp_path: Path,
) -> None:
    gate = asyncio.Event()
    rig = build_rig(tmp_path / "db.sqlite", gate=gate)
    row = await rig.sweeps.start(sweep(GRID_3X4))
    await until(lambda: rig.sandbox.waiting == 4)
    cancel = asyncio.ensure_future(rig.sweeps.cancel(row.sweep_id))
    await asyncio.sleep(0)
    gate.set()
    await cancel
    assert rig.attempts() == 12
    # The gate is open now, so the rerun runs all 12 combinations.
    again = await run_to_end(rig, sweep(GRID_3X4))
    assert rig.attempts() == 12
    assert again.status == "done"
    view = await rig.sweeps.view(again.sweep_id)
    # 11 finish; (qty=2, ext=7) fails by design in the fixture.
    assert view.progress["done"] == 11
    assert view.progress["failed"] == 1
    assert view.progress["cancelled"] == 0
    assert rig.sandbox.active() == 0


async def test_cancel_of_a_finished_sweep_returns_its_status(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, sweep({"qty": [1, 2]}))
    assert row.status == "done"
    again = await rig.sweeps.cancel(row.sweep_id)
    assert again.status == "done"


# 4. Isolated peak (domain)


def test_1d_peak_in_the_middle_fires() -> None:
    # Neighbours of index 2 are 1 and 1: mean 1 < 10 / 2.
    check = check_isolated_peak({(0,): 1.0, (1,): 1.0, (2,): 10.0, (3,): 1.0}, [4])
    assert check is not None and check.fired
    assert check.best == (2,)
    assert check.neighbour_mean == 1.0


def test_1d_peak_on_a_corner_with_a_slope_does_not_fire() -> None:
    # Best at index 0 (10); its one neighbour is 9: 9 is not below 5.
    check = check_isolated_peak({(0,): 10.0, (1,): 9.0, (2,): 8.0, (3,): 7.0}, [4])
    assert check is not None and not check.fired


def test_1d_corner_spike_fires() -> None:
    check = check_isolated_peak({(0,): 10.0, (1,): 1.0, (2,): 1.0}, [3])
    assert check is not None and check.fired


def test_neighbour_mean_exactly_half_of_best_does_not_fire() -> None:
    # Mean of 5 and 5 is 5, which is not below 10 / 2 = 5.
    check = check_isolated_peak({(0,): 5.0, (1,): 10.0, (2,): 5.0}, [3])
    assert check is not None and not check.fired


def test_2d_edge_best_with_five_neighbours() -> None:
    # Shape 3 x 3, best at the top edge (0, 1) = 10. Its neighbours are the five cells
    # (0,0) (0,2) (1,0) (1,1) (1,2).
    flat = {(r, c): 6.0 for r in range(3) for c in range(3)}
    flat[(0, 1)] = 10.0
    check = check_isolated_peak(flat, [3, 3])
    assert check is not None and not check.fired  # mean 6 is not below 5
    assert len(check.neighbours) == 5
    sparse = {(r, c): 1.0 for r in range(3) for c in range(3)}
    sparse[(0, 1)] = 10.0
    lone = check_isolated_peak(sparse, [3, 3])
    assert lone is not None and lone.fired


def test_2d_corner_best_has_three_neighbours() -> None:
    values = {(r, c): 1.0 for r in range(3) for c in range(3)}
    values[(0, 0)] = 10.0
    check = check_isolated_peak(values, [3, 3])
    assert check is not None and check.fired
    assert len(check.neighbours) == 3


def test_tie_for_best_picks_the_first_cell_in_order() -> None:
    values = {(0, 0): 10.0, (2, 2): 10.0, (0, 1): 1.0, (1, 0): 1.0, (1, 1): 1.0}
    check = check_isolated_peak(values, [3, 3])
    assert check is not None
    assert check.best == (0, 0)


def test_all_negative_values_never_fire() -> None:
    check = check_isolated_peak({(0,): -1.0, (1,): -2.0, (2,): -3.0}, [3])
    assert check is not None
    assert not check.fired
    assert check.neighbour_mean is None


def test_all_failed_gives_no_check() -> None:
    assert check_isolated_peak({(0,): None, (1,): None}, [2]) is None


def test_best_zero_does_not_fire() -> None:
    # The best is the maximum, so a best of 0 means no positive cell at all.
    check = check_isolated_peak({(0,): 0.0, (1,): 0.0, (2,): -1.0}, [3])
    assert check is not None and not check.fired


def test_failed_neighbours_are_not_counted_as_zero() -> None:
    # Best 10 at index 1; index 0 failed, index 2 is 9. Only 9 counts: mean 9, no fire.
    check = check_isolated_peak({(0,): None, (1,): 10.0, (2,): 9.0}, [3])
    assert check is not None and not check.fired
    assert check.neighbours == {(2,): 9.0}


def test_best_with_only_failed_neighbours_fires() -> None:
    # Nothing supports the best: the rule fires (the message says no neighbour has a result).
    check = check_isolated_peak({(0,): None, (1,): 10.0, (2,): None}, [3])
    assert check is not None and check.fired
    assert check.neighbour_mean is None


# 5. Heatmap


async def test_heatmap_cells_and_run_ids_equal_the_hand_values(tmp_path: Path) -> None:
    # Return % = qty * ext / 10 (hill path); the cell (qty=2, ext=7) failed.
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, sweep(GRID_3X4))
    view = await rig.sweeps.view(row.sweep_id, x="ext", y="qty")
    cells = view.heatmap["cells"]
    expected = [
        [0.2, 0.5, 0.7, 1.1],
        [0.4, 1.0, None, 2.2],
        [0.6, 1.5, 2.1, 3.3],
    ]
    for got_row, want_row in zip(cells, expected, strict=True):
        for got, want in zip(got_row, want_row, strict=True):
            if want is None:
                assert got is None
            else:
                assert got == pytest.approx(want, abs=1e-9)
    for yi, qty in enumerate([1, 2, 3]):
        for xi, ext in enumerate([2, 5, 7, 11]):
            run_id = view.heatmap["run_ids"][yi][xi]
            if (qty, ext) == (2, 7):
                assert run_id is None
                continue
            record = await rig.registry.find(run_id)
            assert record is not None
            assert record.request.params == {"qty": qty, "ext": ext}


async def test_one_parameter_heatmap_is_a_single_row(tmp_path: Path) -> None:
    # Grid qty [1, 2, 3] with ext at its default 2: 0.2, 0.4, 0.6.
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, sweep({"qty": [1, 2, 3]}))
    view = await rig.sweeps.view(row.sweep_id)
    assert view.heatmap["y"] is None
    assert len(view.heatmap["cells"]) == 1
    assert view.heatmap["cells"][0] == pytest.approx([0.2, 0.4, 0.6], abs=1e-9)


async def test_heatmap_refuses_an_unswept_axis_and_equal_axes(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, sweep(GRID_3X4))
    with pytest.raises(DomainError) as unknown:
        await rig.sweeps.view(row.sweep_id, x="nope", y="qty")
    assert unknown.value.info.location == "x"
    with pytest.raises(DomainError) as same:
        await rig.sweeps.view(row.sweep_id, x="qty", y="qty")
    assert same.value.info.location == "y"


async def test_heatmap_with_only_x_given_picks_the_other_parameter(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, sweep(GRID_3X4))
    view = await rig.sweeps.view(row.sweep_id, x="qty")
    assert view.heatmap["y"] is not None
    assert view.heatmap["y"]["name"] == "ext"


# 6. Restart


async def test_restart_mid_sweep_fails_the_sweep_and_its_runs_and_keeps_attempts(
    tmp_path: Path,
) -> None:
    gate = asyncio.Event()
    rig = build_rig(tmp_path / "db.sqlite", gate=gate)
    row = await rig.sweeps.start(sweep(GRID_3X4))
    await until(lambda: rig.sandbox.waiting == 4)
    recovered = await rig.sweeps.recover()
    assert recovered == 1
    stored = await rig.sweeps.row(row.sweep_id)
    assert stored.status == "failed"
    assert rig.attempts() == 12
    open_runs = rig.db.query(
        "SELECT COUNT(*) AS n FROM runs WHERE sweep_id = ? AND status IN ('queued', 'running')",
        (row.sweep_id,),
    )
    assert int(open_runs[0]["n"]) == 12  # 4 running and 8 queued; the run registry recovers them
    await rig.registry.recover()
    left = rig.db.query(
        "SELECT COUNT(*) AS n FROM runs WHERE sweep_id = ? AND status IN ('queued', 'running')",
        (row.sweep_id,),
    )
    assert int(left[0]["n"]) == 0
    gate.set()
    await rig.sweeps.wait(row.sweep_id)


async def test_second_recover_changes_nothing(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    await run_to_end(rig, sweep({"qty": [1, 2]}))
    assert await rig.sweeps.recover() == 0
