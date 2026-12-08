"""F22 parameter sweeps (U14): validate a grid, record every combination as an attempt before any
job starts, run the combinations as backtests, and report the ranked table, the heatmap, the
isolated-peak check and the deflated Sharpe of the best run."""

import asyncio
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from secrets import token_hex
from typing import Any

from papertrading.application.guard import GuardService
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import SandboxPort, SweepRow, SweepStore
from papertrading.application.run_backtest import RunBacktest, check_request
from papertrading.application.runs import (
    BacktestRequest,
    RunRecord,
    RunRegistry,
    RunStatus,
    code_hash,
)
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.guard.warnings import Notice, NoticeValue
from papertrading.domain.metrics.returns import period_returns
from papertrading.domain.metrics.significance import deflated_sharpe
from papertrading.domain.sweep.grid import expand_grid
from papertrading.domain.sweep.peak import Cell, check_isolated_peak

SWEEP_WORKERS = 4  # backtests of one sweep that run at the same time
DEFAULT_METRIC = "total_return"
METRICS = (
    "total_return",
    "sharpe",
    "sortino",
    "calmar",
    "max_drawdown",
    "profit_factor",
    "win_rate",
    "round_trips",
    "deflated_sharpe",
)
LIST_LIMIT = 20
TABLE_ROWS = 50  # rows of the ranked table in a view; the text shows fewer
CANCELLED_CODE = "sweep_cancelled"


def sweep_not_found(sweep_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="sweep_not_found",
            message=f"No sweep {sweep_id}.",
            hint="sweep ids look like S-1a2b3c4d; start one with run_sweep",
        )
    )


def _invalid(name: str, hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(code="invalid_request", message=f"Invalid '{name}'.", hint=hint, location=name)
    )


@dataclass(frozen=True)
class SweepRequest:
    base: BacktestRequest  # the strategy, symbol, period, settings and the fixed parameters
    grid: Mapping[str, object]


@dataclass
class SweepJob:
    task: "asyncio.Future[None]"
    cancel_requested: bool = False
    skipped: int = 0


@dataclass(frozen=True)
class SweepView:
    row: SweepRow
    metric: str
    progress: dict[str, int]
    table: list[dict[str, Any]]
    heatmap: dict[str, Any]
    best: dict[str, Any] | None
    warnings: list[Notice]
    deflated_sharpe: float | None
    axes: list[str] = field(default_factory=list[str])

    def to_dict(self) -> dict[str, Any]:
        """The view as plain JSON values, for the REST API and the MCP structured result."""
        row = self.row
        error = (
            None if row.error is None else {"code": row.error.code, "message": row.error.message}
        )
        return {
            "sweep_id": row.sweep_id,
            "status": row.status,
            "strategy": row.strategy,
            "strategy_version": row.strategy_version,
            "symbol": row.symbol,
            "timeframe": row.timeframe,
            "axes": dict(row.grid),
            "attempts": row.attempts,
            "metric": self.metric,
            "progress": self.progress,
            "best": self.best,
            "table": self.table[:TABLE_ROWS],
            "heatmap": self.heatmap,
            "warnings": [{"code": n.code, "message": n.message} for n in self.warnings],
            "deflated_sharpe": self.deflated_sharpe,
            "error": error,
        }


def score(record: RunRecord, metric: str) -> float | None:
    """The metric as a score where higher is better (max_drawdown is the negated drawdown).
    Only finished runs have a score; a failed run is an empty cell."""
    m = record.metrics
    if record.status is not RunStatus.DONE or m is None:
        return None
    trades = m.trades_all
    values: dict[str, float | None] = {
        "total_return": m.total_return_pct,
        "sharpe": m.sharpe,
        "sortino": m.sortino,
        "calmar": m.calmar,
        "max_drawdown": None if m.max_drawdown_pct is None else -abs(m.max_drawdown_pct),
        "profit_factor": trades.profit_factor,
        "win_rate": trades.win_rate_pct,
        "round_trips": float(trades.trades),
        "deflated_sharpe": m.deflated_sharpe,
    }
    value = values[metric]
    return value if value is not None and math.isfinite(value) else None


def _position(values: Sequence[object], value: object) -> int | None:
    try:
        return values.index(value)
    except ValueError:
        return None


def _cell(run: RunRecord, axes: Mapping[str, list[object]]) -> Cell | None:
    positions = [_position(values, run.request.params.get(name)) for name, values in axes.items()]
    if any(position is None for position in positions):
        return None
    return tuple(position for position in positions if position is not None)


def _values_at(cell: Cell, axes: Mapping[str, list[object]]) -> dict[str, object]:
    return {name: axes[name][index] for name, index in zip(axes, cell, strict=True)}


class SweepService:
    def __init__(
        self,
        store: SweepStore,
        backtests: RunBacktest,
        registry: RunRegistry,
        market: MarketDataService,
        sandbox: SandboxPort,
        guard: GuardService,
        clock: Callable[[], int],
        workers: int = SWEEP_WORKERS,
    ) -> None:
        self._store = store
        self._backtests = backtests
        self._registry = registry
        self._market = market
        self._sandbox = sandbox
        self._guard = guard
        self._clock = clock
        self._workers = workers
        self._jobs: dict[str, SweepJob] = {}

    async def start(self, req: SweepRequest) -> SweepRow:
        """Validate, record every combination as an attempt, then run the backtests in the
        background. Nothing is recorded when validation fails."""
        check_request(req.base)
        info = await self._market.symbol_info(req.base.symbol)
        declared = await self._declared(req.base.code, info, req.base.seed)
        plan = expand_grid(req.grid, declared)
        fixed = dict(req.base.params)
        requests = [replace(req.base, params={**fixed, **combo}) for combo in plan.combinations]
        for request in requests:
            await self._guard.guard_request(request)
        sweep_id = f"S-{token_hex(4)}"
        records = [await self._backtests.start(request, sweep_id) for request in requests]
        for record in records:
            await asyncio.to_thread(
                self._guard.register_attempt, record.request, record.run_id, None
            )
        row = SweepRow(
            sweep_id=sweep_id,
            strategy=req.base.strategy,
            strategy_version=req.base.strategy_version,
            code_hash=code_hash(req.base.code),
            symbol=req.base.symbol,
            timeframe=req.base.timeframe,
            start=req.base.start,
            end=req.base.end,
            settings={
                "initial_quote": str(req.base.initial_quote),
                "slippage_bps": str(req.base.slippage_bps),
                "max_volume_pct": None
                if req.base.max_volume_pct is None
                else str(req.base.max_volume_pct),
                "bar_magnifier": req.base.bar_magnifier,
                "seed": req.base.seed,
            },
            params=fixed,
            grid={name: list(values) for name, values in plan.axes.items()},
            status="running",
            attempts=len(records),
            created=self._clock(),
            run_ids=[record.run_id for record in records],
        )
        await asyncio.to_thread(self._store.save, row)
        self._jobs[sweep_id] = SweepJob(task=asyncio.ensure_future(self._drive(sweep_id, records)))
        return row

    async def _declared(self, code: str, info: SymbolInfo, seed: int) -> dict[str, object]:
        session = await self._sandbox.open(code, {}, info, seed, [], {})
        try:
            return dict(session.params)
        finally:
            await session.close()

    async def _drive(self, sweep_id: str, records: list[RunRecord]) -> None:
        job = self._jobs[sweep_id]
        gate = asyncio.Semaphore(self._workers)

        async def one(record: RunRecord) -> None:
            async with gate:
                if job.cancel_requested:
                    job.skipped += 1
                    await self._skip(record)
                    return
                await self._backtests.run(record)

        status, error = "done", None
        tasks = [asyncio.ensure_future(one(record)) for record in records]
        try:
            await asyncio.gather(*tasks)
        except Exception as exc:  # the sweep itself failed; each run keeps its own state
            # Stop the runs still waiting or running: a failed sweep runs nothing more.
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            status = "failed"
            error = ErrorInfo(
                code="internal_error",
                message=f"{type(exc).__name__}: {exc}",
                hint="the server log has the traceback",
            )
        if job.skipped or (job.cancel_requested and status == "done"):
            status = "cancelled"
        await asyncio.to_thread(self._store.finish, sweep_id, status, self._clock(), error)
        self._jobs.pop(sweep_id, None)

    async def _skip(self, record: RunRecord) -> None:
        record.status = RunStatus.FAILED
        record.error = ErrorInfo(
            code=CANCELLED_CODE,
            message="The sweep was cancelled before this run started.",
            hint="its attempt stays counted; run this combination again if you need it",
        )
        record.timings["finished"] = self._clock()
        await self._registry.save(record)

    async def cancel(self, sweep_id: str) -> SweepRow:
        """Stop the sweep. Runs that have not started never run; the call returns when the runs
        that already started have finished, so nothing of this sweep runs afterwards."""
        job = self._jobs.get(sweep_id)
        if job is not None:
            job.cancel_requested = True
            await job.task
        return await self.row(sweep_id)

    async def row(self, sweep_id: str) -> SweepRow:
        row = await asyncio.to_thread(self._store.get, sweep_id)
        if row is None:
            raise sweep_not_found(sweep_id)
        return row

    async def recent(self, limit: int = LIST_LIMIT) -> list[SweepRow]:
        return await asyncio.to_thread(self._store.recent, limit)

    async def recover(self) -> int:
        """Mark sweeps left running by a stopped app as failed. Returns how many."""
        return await asyncio.to_thread(self._store.mark_interrupted, self._clock())

    async def wait(self, sweep_id: str) -> None:
        """Wait until the sweep's background work has finished."""
        job = self._jobs.get(sweep_id)
        if job is not None:
            await job.task

    async def view(
        self,
        sweep_id: str,
        x: str | None = None,
        y: str | None = None,
        metric: str = DEFAULT_METRIC,
    ) -> SweepView:
        if metric not in METRICS:
            raise _invalid("metric", f"metric must be one of {', '.join(METRICS)}")
        row = await self.row(sweep_id)
        loaded = await asyncio.gather(*(self._registry.find(run_id) for run_id in row.run_ids))
        runs = [run for run in loaded if run is not None]
        axes = list(row.grid)
        table = _table(runs, row.grid, metric)
        return SweepView(
            row=row,
            metric=metric,
            progress=_progress(runs, len(row.run_ids)),
            table=table,
            heatmap=_heatmap(runs, row.grid, metric, x, y),
            best=table[0] if table and table[0]["score"] is not None else None,
            warnings=_peak_warnings(runs, row.grid, metric),
            deflated_sharpe=_best_dsr(runs, metric, row.attempts),
            axes=axes,
        )


def _progress(runs: list[RunRecord], total: int) -> dict[str, int]:
    counts = {"total": total, "queued": 0, "running": 0, "done": 0, "failed": 0, "cancelled": 0}
    for run in runs:
        if run.error is not None and run.error.code == CANCELLED_CODE:
            counts["cancelled"] += 1
        else:
            counts[str(run.status)] += 1
    counts["queued"] += total - len(runs)
    return counts


def _table(
    runs: list[RunRecord], grid: Mapping[str, list[object]], metric: str
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for run in runs:
        rows.append(
            {
                "run_id": run.run_id,
                "status": str(run.status),
                "params": {name: run.request.params.get(name) for name in grid},
                "score": score(run, metric),
                "total_return_pct": None if run.metrics is None else run.metrics.total_return_pct,
                "warnings": list(run.warnings),
                "error": None if run.error is None else run.error.message,
            }
        )
    ordered = sorted(rows, key=lambda item: (item["score"] is None, -(item["score"] or 0.0)))
    for rank, item in enumerate(ordered, start=1):
        item["rank"] = rank if item["score"] is not None else None
    return ordered


def _peak_warnings(
    runs: list[RunRecord], grid: Mapping[str, list[object]], metric: str
) -> list[Notice]:
    if not grid:
        return []
    shape = [len(values) for values in grid.values()]
    cells: dict[Cell, float | None] = {}
    for run in runs:
        cell = _cell(run, grid)
        if cell is not None:
            cells[cell] = score(run, metric)
    check = check_isolated_peak(cells, shape)
    if check is None or not check.fired:
        return []
    best = _values_at(check.best, grid)
    if check.neighbour_mean is None:
        around = "no neighbour has a result"
    else:
        listed = "; ".join(
            f"{_values_at(cell, grid)} = {value:.4g}"
            for cell, value in sorted(check.neighbours.items())
        )
        around = f"its neighbours are {listed} (mean {check.neighbour_mean:.4g})"
    message = (
        f"the best {best} scores {check.best_value:.4g}, but {around}; "
        "it is an isolated peak, not a stable area"
    )
    values: dict[str, NoticeValue] = {
        "best_value": check.best_value,
        "neighbour_count": float(len(check.neighbours)),
    }
    return [Notice("isolated_peak", message, values)]


def _heatmap(
    runs: list[RunRecord],
    grid: Mapping[str, list[object]],
    metric: str,
    x: str | None,
    y: str | None,
) -> dict[str, Any]:
    names = list(grid)
    x_name = names[0] if x is None else x
    if y is None:
        # The first other swept parameter, so x alone never collides with the default y.
        others = [name for name in names if name != x_name]
        y_name = others[0] if others else None
    else:
        y_name = y
    for label, name in (("x", x_name), ("y", y_name)):
        if name is not None and name not in grid:
            raise _invalid(label, f"{name} is not swept in this sweep; swept: {', '.join(names)}")
    if y_name is not None and y_name == x_name:
        raise _invalid("y", "give two different parameters for the heatmap")
    x_values = list(grid[x_name])
    y_values: list[object] = [None] if y_name is None else list(grid[y_name])
    cells: list[list[float | None]] = [[None] * len(x_values) for _ in y_values]
    # The run behind each cell's value (the best one when other parameters vary), so every cell
    # links to its run however large the sweep; the ranked table is capped at TABLE_ROWS.
    run_ids: list[list[str | None]] = [[None] * len(x_values) for _ in y_values]
    for run in runs:
        value = score(run, metric)
        xi = _position(x_values, run.request.params.get(x_name))
        yi = 0 if y_name is None else _position(y_values, run.request.params.get(y_name))
        if value is None or xi is None or yi is None:
            continue
        current = cells[yi][xi]
        if current is None or value > current:
            cells[yi][xi] = value
            run_ids[yi][xi] = run.run_id
    return {
        "x": {"name": x_name, "values": x_values},
        "y": None if y_name is None else {"name": y_name, "values": y_values},
        "metric": metric,
        "cells": cells,
        "run_ids": run_ids,
    }


def _best_dsr(runs: list[RunRecord], metric: str, attempts: int) -> float | None:
    """The deflated Sharpe of the best finished run, against the sweep's attempt count."""
    valued = [(score(run, metric), run) for run in runs]
    finished = [(value, run) for value, run in valued if value is not None]
    if not finished:
        return None
    best = max(finished, key=lambda item: item[0])[1]
    if best.metrics is None:
        return None
    returns = period_returns([float(point.equity) for point in best.equity_curve])
    sharpes = [
        run.metrics.sharpe_per_period
        for run in runs
        if run.metrics is not None and run.metrics.sharpe_per_period is not None
    ]
    return deflated_sharpe(returns, sharpes, attempts)
