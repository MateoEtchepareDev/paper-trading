"""Parameter sweeps (F22) as MCP tools: run_sweep, get_sweep and cancel_sweep.

run_sweep returns the sweep id at once; get_sweep reports progress, the best rows, the heatmap
for two parameters and the warnings; cancel_sweep stops the unstarted runs. Every combination
counts as an attempt, and the text says so."""

from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.formatters import fmt_num
from papertrading.adapters.inbound.mcp.tools import _text, reports_failures, tool_errors
from papertrading.application.runs import BacktestRequest, finite_decimal, invalid_request
from papertrading.application.strategies import StrategyService
from papertrading.application.sweeps import (
    DEFAULT_METRIC,
    METRICS,
    SweepRequest,
    SweepService,
    SweepView,
)
from papertrading.application.times import parse_time

TABLE_LINES = 10


def _progress_line(view: SweepView) -> str:
    p = view.progress
    return (
        f"{p['done']} done, {p['failed']} failed, {p['cancelled']} cancelled, "
        f"{p['running']} running, {p['queued']} queued of {p['total']}"
    )


def _row_line(item: dict[str, Any]) -> str:
    params = ", ".join(f"{name}={value}" for name, value in item["params"].items())
    rank = "-" if item["rank"] is None else str(item["rank"])
    if item["score"] is None:
        detail = item["error"] or item["status"]
        return f"{rank}. {params}: no result ({detail}) [{item['run_id']}]"
    warned = f", {len(item['warnings'])} warning(s)" if item["warnings"] else ""
    return f"{rank}. {params}: {fmt_num(item['score'], 4)}{warned} [{item['run_id']}]"


def sweep_text(view: SweepView) -> str:
    row = view.row
    lines = [
        f"Sweep {row.sweep_id} {row.status}: {_progress_line(view)}. Attempts counted: "
        f"{row.attempts}. Ranked by {view.metric}."
    ]
    if view.best is not None:
        lines.append(f"Best: {_row_line(view.best)}")
    lines.extend(_row_line(item) for item in view.table[:TABLE_LINES])
    if len(view.table) > TABLE_LINES:
        lines.append(f"... {len(view.table) - TABLE_LINES} more rows in the structured result")
    if view.deflated_sharpe is not None:
        lines.append(
            f"Deflated Sharpe of the best run, with {row.attempts} attempts: "
            f"{fmt_num(view.deflated_sharpe, 3)}"
        )
    lines.extend(f"Warning: {notice.message}" for notice in view.warnings)
    return "\n".join(lines)


class SweepTools:
    def __init__(self, sweeps: SweepService, strategies: StrategyService) -> None:
        self._sweeps = sweeps
        self._strategies = strategies

    def register(self, server: FastMCP) -> None:
        server.add_tool(
            self.run_sweep,
            name="run_sweep",
            description="Run one saved strategy (or code) over a grid of parameter values. Each "
            "combination is a backtest and counts as an attempt, so keep grids small. grid maps "
            "a declared parameter to a list of values or to {from, to, step}; 2 to 200 "
            "combinations. Returns the sweep id at once: poll get_sweep, stop with cancel_sweep.",
        )
        server.add_tool(
            self.get_sweep,
            name="get_sweep",
            description="A sweep's status, progress, ranked table, heatmap for two parameters (x "
            "and y, others take their best) and warnings. metric: "
            + ", ".join(METRICS)
            + ". An isolated_peak warning means the best result has no stable neighbours.",
        )
        server.add_tool(
            self.cancel_sweep,
            name="cancel_sweep",
            description="Stop a running sweep. Runs not yet started never run; the attempts stay "
            "counted.",
        )

    @reports_failures
    async def run_sweep(
        self,
        symbol: str,
        timeframe: str,
        start: str | int,
        end: str | int,
        grid: dict[str, Any],
        code: str | None = None,
        strategy: str | None = None,
        params: dict[str, Any] | None = None,
        initial_quote: float = 10000.0,
        seed: int = 0,
        bar_magnifier: bool = False,
    ) -> CallToolResult:
        with tool_errors():
            if (code is None) == (strategy is None):
                raise invalid_request(
                    "code", "give exactly one of code, or strategy='name' or 'name@version'"
                )
            run_code = code or ""
            strategy_name: str | None = None
            strategy_version: int | None = None
            if strategy is not None:
                resolved = await self._strategies.resolve(strategy)
                run_code = resolved.code
                strategy_name, strategy_version = resolved.name, resolved.version
            base = BacktestRequest(
                code=run_code,
                symbol=symbol,
                timeframe=timeframe,
                start=parse_time(start, "start"),
                end=parse_time(end, "end"),
                params=params or {},
                initial_quote=finite_decimal("initial_quote", initial_quote),
                bar_magnifier=bar_magnifier,
                seed=seed,
                strategy=strategy_name,
                strategy_version=strategy_version,
            )
            row = await self._sweeps.start(SweepRequest(base=base, grid=grid))
        combinations = len(row.run_ids)
        text = (
            f"Sweep {row.sweep_id} started: {combinations} combinations, {row.attempts} attempts "
            f"counted before any run. Poll get_sweep with sweep_id {row.sweep_id}."
        )
        structured = {
            "sweep_id": row.sweep_id,
            "status": row.status,
            "combinations": combinations,
            "attempts": row.attempts,
            "run_ids": list(row.run_ids),
        }
        return _text(text, structured)

    @reports_failures
    async def get_sweep(
        self,
        sweep_id: str,
        x: str | None = None,
        y: str | None = None,
        metric: str = DEFAULT_METRIC,
    ) -> CallToolResult:
        with tool_errors():
            view = await self._sweeps.view(sweep_id, x, y, metric)
        return _text(sweep_text(view), view.to_dict())

    @reports_failures
    async def cancel_sweep(self, sweep_id: str) -> CallToolResult:
        with tool_errors():
            row = await self._sweeps.cancel(sweep_id)
        text = f"Sweep {row.sweep_id} is {row.status}. Its attempts stay counted: {row.attempts}."
        return _text(
            text, {"sweep_id": row.sweep_id, "status": row.status, "attempts": row.attempts}
        )
