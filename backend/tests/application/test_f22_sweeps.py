"""F22 sweeps through the application service, against the fixture in f22_support.

Hand values (see f22_support): return% = qty * ext / 10 on the hill path, and
qty * (p_(ext+1) - 110) / 100 with p_12 = 1000 on the spike path. The (qty=2, ext=7) combination
fails by design."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from application.f22_support import END, START, build_rig
from papertrading.adapters.outbound.storage.sweep_store import SqliteSweepStore
from papertrading.application.ports import RunQuery, SweepRow
from papertrading.application.runs import BacktestRequest, CompareRuns, ListRuns
from papertrading.application.sweeps import SweepRequest
from papertrading.application.validate_holdout import ValidateOnHoldout
from papertrading.domain.errors import DomainError
from papertrading.domain.metrics.returns import period_returns
from papertrading.domain.metrics.significance import deflated_sharpe
from papertrading.domain.sweep.grid import MAX_COMBINATIONS

GRID: dict[str, Any] = {"qty": [1, 2, 3], "ext": [2, 5, 7, 11]}  # 3 x 4 = 12 combinations


def request(grid: dict[str, Any] | None = None, **changes: Any) -> SweepRequest:
    from decimal import Decimal

    base = BacktestRequest(
        code="# f22 fixture strategy",
        symbol="BTCUSDT",
        timeframe="1h",
        start=START,
        end=END,
        initial_quote=Decimal("10000"),
        slippage_bps=Decimal("0"),
        seed=0,
        params=changes.get("params", {}),
    )
    return SweepRequest(base=base, grid=GRID if grid is None else grid)


async def run_to_end(rig: Any, req: SweepRequest) -> SweepRow:
    row = await rig.sweeps.start(req)
    await rig.sweeps.wait(row.sweep_id)
    return await rig.sweeps.row(row.sweep_id)


# AC1 through the service: nothing is recorded when validation fails.
@pytest.mark.parametrize(
    "grid",
    [
        {"nope": [1, 2]},  # unknown parameter: grid.nope
        {"qty": [1, 2.5]},  # wrong type: grid.qty[1]
        {"qty": {"from": 3, "to": 1, "step": 1}},  # bad range: grid.qty
        {"ext": {"from": 1, "to": 201, "step": 1}},  # 201 combinations
        {"qty": [1]},  # 1 combination
    ],
)
async def test_invalid_grid_records_nothing(tmp_path: Path, grid: dict[str, Any]) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    with pytest.raises(DomainError):
        await rig.sweeps.start(request(grid))
    assert rig.attempts() == 0
    assert rig.sweep_rows() == 0
    assert rig.db.query("SELECT COUNT(*) AS n FROM runs")[0]["n"] == 0


async def test_field_location_reaches_the_caller(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    with pytest.raises(DomainError) as caught:
        await rig.sweeps.start(request({"qty": [1, 2], "ext": [2, "x"]}))
    assert caught.value.info.location == "grid.ext[1]"
    assert MAX_COMBINATIONS == 200


# AC2: 3 x 4 adds 12 attempts before any job runs.
async def test_attempts_are_counted_before_any_job(tmp_path: Path) -> None:
    gate = asyncio.Event()
    rig = build_rig(tmp_path / "db.sqlite", gate=gate)
    row = await rig.sweeps.start(request())
    # The gate holds every run's session, so no backtest has started yet.
    assert rig.attempts() == 12
    assert rig.sandbox.waiting == 0
    assert row.status == "running"
    gate.set()
    await rig.sweeps.wait(row.sweep_id)
    assert rig.attempts() == 12


async def test_rerun_adds_no_attempts_and_one_new_value_adds_three(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    await run_to_end(rig, request())
    assert rig.attempts() == 12
    await run_to_end(rig, request())  # identical combinations
    assert rig.attempts() == 12
    # ext 7 becomes 9: the 3 combinations with ext 9 are new; the other 9 are the same.
    await run_to_end(rig, request({"qty": [1, 2, 3], "ext": [2, 5, 9, 11]}))
    assert rig.attempts() == 15


async def test_cancel_keeps_attempts_and_runs_no_more_jobs(tmp_path: Path) -> None:
    gate = asyncio.Event()
    rig = build_rig(tmp_path / "db.sqlite", gate=gate)
    row = await rig.sweeps.start(request())
    for _ in range(500):  # the first four runs (the worker limit) are inside the gate
        if rig.sandbox.waiting == 4:
            break
        await asyncio.sleep(0.01)
    assert rig.sandbox.waiting == 4
    cancel = asyncio.ensure_future(rig.sweeps.cancel(row.sweep_id))
    await asyncio.sleep(0)  # the flag is set before cancel waits for the started runs
    gate.set()
    cancelled = await cancel
    assert cancelled.status == "cancelled"
    assert rig.attempts() == 12  # the person saw the grid, so the attempts stay
    view = await rig.sweeps.view(row.sweep_id)
    # 4 runs started and finished (the worker limit); 8 never started.
    assert view.progress["done"] == 4
    assert view.progress["cancelled"] == 8
    assert rig.sandbox.active() == 0  # nothing of the sweep is still running
    assert len(rig.sandbox.sessions) == 4 + 1  # four runs plus the probe


# AC3: the ranked table and the heatmap equal the hand values on the hill path.
HILL_RANKED = [  # (qty, ext, return %) in order, qty * ext / 10
    (3, 11, 3.3),
    (2, 11, 2.2),
    (3, 7, 2.1),
    (3, 5, 1.5),
    (1, 11, 1.1),
    (2, 5, 1.0),
    (1, 7, 0.7),
    (3, 2, 0.6),
    (1, 5, 0.5),
    (2, 2, 0.4),
    (1, 2, 0.2),
]


async def test_ranking_and_heatmap_equal_the_hand_values(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, request())
    assert row.status == "done"
    view = await rig.sweeps.view(row.sweep_id, x="ext", y="qty", metric="total_return")
    ranked = [item for item in view.table if item["score"] is not None]
    assert len(ranked) == 11
    for item, (qty, ext, expected) in zip(ranked, HILL_RANKED, strict=True):
        assert item["params"] == {"qty": qty, "ext": ext}
        assert item["score"] == pytest.approx(expected, abs=1e-6)
    assert view.best is not None and view.best["params"] == {"qty": 3, "ext": 11}
    failed = view.table[-1]
    assert failed["score"] is None
    assert failed["params"] == {"qty": 2, "ext": 7}
    assert "division by zero" in failed["error"]
    cells = view.heatmap["cells"]
    assert view.heatmap["x"]["values"] == [2, 5, 7, 11]
    assert view.heatmap["y"]["values"] == [1, 2, 3]
    assert cells[0] == pytest.approx([0.2, 0.5, 0.7, 1.1], abs=1e-6)
    assert cells[1][0] == pytest.approx(0.4, abs=1e-6)
    assert cells[1][1] == pytest.approx(1.0, abs=1e-6)
    assert cells[1][2] is None  # the failed run is an empty cell
    assert cells[1][3] == pytest.approx(2.2, abs=1e-6)
    assert cells[2] == pytest.approx([0.6, 1.5, 2.1, 3.3], abs=1e-6)
    assert view.warnings == []  # a smooth hill: no isolated peak
    # Lead (F22): each filled cell names the run that gave its value, beyond the table's cap too.
    by_id = {item["run_id"]: item for item in view.table}
    run_ids = view.heatmap["run_ids"]
    for yi, qty in enumerate([1, 2, 3]):
        for xi, ext in enumerate([2, 5, 7, 11]):
            if cells[yi][xi] is None:
                assert run_ids[yi][xi] is None
                continue
            item = by_id[run_ids[yi][xi]]
            assert item["params"] == {"qty": qty, "ext": ext}
            assert item["score"] == pytest.approx(cells[yi][xi], abs=1e-6)


@pytest.mark.parametrize(
    "metric",
    [
        "total_return",
        "sharpe",
        "sortino",
        "calmar",
        "max_drawdown",
        "profit_factor",
        "win_rate",
        "round_trips",
        "deflated_sharpe",
    ],
)
async def test_sorting_by_each_metric_orders_the_scores(tmp_path: Path, metric: str) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, request())
    view = await rig.sweeps.view(row.sweep_id, metric=metric)
    scores = [item["score"] for item in view.table]
    finite = [s for s in scores if s is not None]
    assert finite == sorted(finite, reverse=True)
    assert scores[len(finite) :] == [None] * (len(scores) - len(finite))  # failed runs last


async def test_unknown_metric_and_axis_are_refused(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, request())
    with pytest.raises(DomainError) as metric_error:
        await rig.sweeps.view(row.sweep_id, metric="vibes")
    assert metric_error.value.info.location == "metric"
    with pytest.raises(DomainError) as axis_error:
        await rig.sweeps.view(row.sweep_id, x="nope")
    assert axis_error.value.info.location == "x"


# AC4: the isolated peak fires on a spike and not on the hill; the DSR uses the attempt count.
async def test_isolated_peak_fires_on_a_spike(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite", spike=True)
    row = await run_to_end(rig, request())
    view = await rig.sweeps.view(row.sweep_id)
    # Best (qty 3, ext 11): 3 * (1000 - 110) / 100 = 26.7. Its neighbours: (2, 11) = 17.8 and
    # (3, 7) = 2.1; (2, 7) failed. Mean 9.95 is below half of 26.7 (13.35), so it fires.
    assert view.best is not None
    assert view.best["score"] == pytest.approx(26.7, abs=1e-6)
    codes = [notice.code for notice in view.warnings]
    assert codes == ["isolated_peak"]
    assert "26.7" in view.warnings[0].message and "9.95" in view.warnings[0].message


async def test_no_isolated_peak_on_the_hill(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, request())
    view = await rig.sweeps.view(row.sweep_id)
    # Best 3.3; neighbours 2.2 and 2.1 (mean 2.15 >= 1.65), so no warning.
    assert view.warnings == []


async def test_deflated_sharpe_of_the_best_uses_the_attempt_count(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, request())
    view = await rig.sweeps.view(row.sweep_id)
    best = await rig.registry.find(view.best["run_id"])  # type: ignore[index]
    assert best is not None and best.metrics is not None
    returns = period_returns([float(p.equity) for p in best.equity_curve])
    sharpes = [
        run.metrics.sharpe_per_period
        for run in [await rig.registry.find(r) for r in row.run_ids]
        if run is not None and run.metrics is not None and run.metrics.sharpe_per_period is not None
    ]
    expected = deflated_sharpe(returns, sharpes, 12)
    assert view.deflated_sharpe == pytest.approx(expected)
    assert best.metrics.deflated_sharpe == pytest.approx(expected)  # the run's own DSR agrees
    # More attempts make the same result less impressive.
    two_attempts = deflated_sharpe(returns, sharpes, 2)
    assert expected is not None and two_attempts is not None and two_attempts > expected


# AC5: the runs are normal runs: listed by sweep, compared, and validated on the holdout.
async def test_runs_of_a_sweep_are_normal_runs(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    row = await run_to_end(rig, request())
    rows, total = await ListRuns(rig.registry).execute(RunQuery(sweep_id=row.sweep_id, limit=100))
    assert total == 12
    assert all(item.sweep_id == row.sweep_id for item in rows)
    first, second = row.run_ids[0], row.run_ids[1]  # (qty 1, ext 2) and (qty 1, ext 5)
    comparison = await CompareRuns(rig.registry).execute([first, second])
    assert comparison.differences == ["params"]  # only the swept parameter differs


async def test_a_sweep_run_is_validated_on_the_holdout(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite", holdout_pct=20.0)
    row = await run_to_end(rig, request())
    best_id = row.run_ids[-1]
    check = await ValidateOnHoldout(rig.market, rig.backtests, rig.registry, rig.guard).execute(
        best_id
    )
    assert check.source.sweep_id == row.sweep_id
    assert check.holdout.kind == "holdout"


async def test_running_sweep_is_failed_after_a_restart(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    store = SqliteSweepStore(rig.db)
    store.save(
        SweepRow(
            sweep_id="S-deadbeef",
            strategy=None,
            strategy_version=None,
            code_hash="x",
            symbol="BTCUSDT",
            timeframe="1h",
            start=START,
            end=END,
            settings={},
            params={},
            grid={"qty": [1, 2]},
            status="running",
            attempts=2,
            created=1,
            run_ids=[],
        )
    )
    assert await rig.sweeps.recover() == 1
    row = await rig.sweeps.row("S-deadbeef")
    assert row.status == "failed"
    assert row.error is not None and row.error.code == "sweep_interrupted"


async def test_unknown_sweep_is_not_found(tmp_path: Path) -> None:
    rig = build_rig(tmp_path / "db.sqlite")
    with pytest.raises(DomainError) as caught:
        await rig.sweeps.view("S-00000000")
    assert caught.value.info.code == "sweep_not_found"
