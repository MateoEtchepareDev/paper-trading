"""Parameter sweeps (F22): start a grid, list sweeps, read one with its table and heatmap, and
cancel. Every combination counts as an attempt; the response says how many were counted."""

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.application.ports import SweepRow
from papertrading.application.runs import BacktestRequest, finite_decimal, invalid_request
from papertrading.application.sweeps import (
    DEFAULT_METRIC,
    LIST_LIMIT,
    METRICS,
    SweepRequest,
    SweepService,
)
from papertrading.domain.errors import DomainError, ErrorInfo

router = APIRouter()


class SweepIn(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=30)
    timeframe: str = Field(..., min_length=1, max_length=10)
    start: int = Field(..., ge=0, description="ms since the epoch, UTC")
    end: int = Field(..., ge=1, description="ms since the epoch, UTC")
    strategy: str | None = Field(None, description="name or name@version")
    code: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    grid: dict[str, Any] = Field(..., description="name to a list of values or {from,to,step}")
    initial_quote: float = 10000.0
    bar_magnifier: bool = False
    seed: int = 0
    metric: str | None = Field(
        None,
        description="ranking metric: " + ", ".join(METRICS) + f" (default {DEFAULT_METRIC})",
    )


def _service(api: ApiContext) -> SweepService:
    if api.sweeps is None:
        raise DomainError(
            ErrorInfo(code="sweeps_unavailable", message="Sweeps are not available.", hint=None)
        )
    return api.sweeps


def _brief(row: SweepRow) -> dict[str, Any]:
    return {
        "sweep_id": row.sweep_id,
        "status": row.status,
        "strategy": row.strategy,
        "strategy_version": row.strategy_version,
        "symbol": row.symbol,
        "timeframe": row.timeframe,
        "attempts": row.attempts,
        "combinations": len(row.run_ids),
        "created": row.created,
        "finished": row.finished,
    }


@router.post("/sweeps", summary="Start a parameter sweep over a grid; returns its id at once")
async def start_sweep(api: ApiDep, body: SweepIn) -> dict[str, Any]:
    service = _service(api)
    if body.metric is not None and body.metric not in METRICS:
        raise invalid_request("metric", f"metric must be one of {', '.join(METRICS)}")
    code, strategy, version = body.code or "", body.strategy, None
    if (body.code is None) == (body.strategy is None):
        raise invalid_request("code", "give exactly one of code, or strategy")
    if body.strategy is not None:
        resolved = await api.services.strategies.resolve(body.strategy)
        code, strategy, version = resolved.code, resolved.name, resolved.version
    base = BacktestRequest(
        code=code,
        symbol=body.symbol,
        timeframe=body.timeframe,
        start=body.start,
        end=body.end,
        params=body.params,
        initial_quote=finite_decimal("initial_quote", body.initial_quote),
        bar_magnifier=body.bar_magnifier,
        seed=body.seed,
        strategy=strategy,
        strategy_version=version,
    )
    row = await service.start(SweepRequest(base=base, grid=body.grid))
    metric = body.metric or DEFAULT_METRIC
    return _brief(row) | {"run_ids": list(row.run_ids), "metric": metric}


@router.get("/sweeps", summary="Recent sweeps, newest first")
async def list_sweeps(
    api: ApiDep,
    limit: int = Query(LIST_LIMIT, ge=1, le=100),
) -> dict[str, Any]:
    rows = await _service(api).recent(limit)
    return {"sweeps": [_brief(row) for row in rows]}


@router.get("/sweeps/{sweep_id}", summary="A sweep with its table, heatmap and warnings")
async def get_sweep(
    api: ApiDep,
    sweep_id: str,
    x: str | None = Query(None, description="parameter on the heatmap's x axis"),
    y: str | None = Query(None, description="parameter on the heatmap's y axis"),
    metric: str = Query("total_return", description=", ".join(METRICS)),
) -> dict[str, Any]:
    view = await _service(api).view(sweep_id, x, y, metric)
    return view.to_dict()


@router.post("/sweeps/{sweep_id}/cancel", summary="Cancel a sweep; unstarted runs never run")
async def cancel_sweep(api: ApiDep, sweep_id: str) -> dict[str, Any]:
    return _brief(await _service(api).cancel(sweep_id))
