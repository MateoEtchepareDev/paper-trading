"""U5 to U9: start a backtest, read runs, compare them, page through their details and check the
holdout. Each route calls the same use cases as the MCP tools."""

from typing import Any

from fastapi import APIRouter, Query, Response

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.presenters import (
    compare_out,
    metrics_out,
    notice_out,
    run_list_out,
    run_out,
)
from papertrading.adapters.inbound.rest.schemas import (
    CompareOut,
    EquityOut,
    FillsPage,
    GuardOut,
    HoldoutOut,
    LogsPage,
    OrdersPage,
    ReportOut,
    RunIn,
    RunListOut,
    RunOut,
    TradesPage,
)
from papertrading.application.benchmark import buy_and_hold
from papertrading.application.futures_settings import resolve_futures
from papertrading.application.ports import TIMEFRAME_MS, RunQuery
from papertrading.application.runs import (
    BacktestRequest,
    RunRecord,
    finite_decimal,
    invalid_request,
    run_not_found,
)
from papertrading.application.times import parse_time
from papertrading.domain.engine.step import EquityPoint

router = APIRouter()
PAGE_DEFAULT = 50
PAGE_MAX = 500
POINTS_DEFAULT = 1000
POINTS_MAX = 10000
POINTS_MIN = 4


def downsample_indices(values: list[float], keep: int) -> list[int]:
    """Evenly spaced indices, always with the first, last, minimum and maximum value."""
    count = len(values)
    if count <= keep:
        return list(range(count))
    picks = {0, count - 1}
    picks.add(min(range(count), key=lambda i: values[i]))
    picks.add(max(range(count), key=lambda i: values[i]))
    fill = keep - len(picks)
    for k in range(fill):
        picks.add(round(k * (count - 1) / max(fill - 1, 1)))
    return sorted(picks)


def downsample(points: list[EquityPoint], keep: int) -> list[EquityPoint]:
    picks = downsample_indices([float(p.equity) for p in points], keep)
    return [points[i] for i in picks]


async def _start(api: ApiContext, body: RunIn) -> RunRecord:
    if (body.code is None) == (body.strategy is None):
        raise invalid_request(
            "code", "give exactly one of code, or strategy='name' or 'name@version'"
        )
    run_code = body.code or ""
    strategy_name: str | None = None
    strategy_version: int | None = None
    if body.strategy is not None:
        resolved = await api.services.strategies.resolve(body.strategy)
        run_code = resolved.code
        strategy_name, strategy_version = resolved.name, resolved.version
    futures = resolve_futures(
        api.services.futures_settings,
        body.symbol,
        body.market,
        body.leverage,
        body.margin_mode,
        body.position_mode,
        body.trigger_price_type,
    )
    request = BacktestRequest(
        code=run_code,
        symbol=body.symbol,
        timeframe=body.timeframe,
        start=parse_time(body.start, "start"),
        end=parse_time(body.end, "end"),
        params=body.params,
        initial_quote=finite_decimal("initial_quote", body.initial_quote),
        bar_magnifier=body.bar_magnifier,
        seed=body.seed,
        strategy=strategy_name,
        strategy_version=strategy_version,
        market=body.market,
        leverage=futures.leverage,
        margin_mode=futures.margin_mode,
        position_mode=futures.position_mode,
        trigger_price_type=futures.trigger_price_type,
    )
    return await api.services.backtests.start(request)


async def _record(api: ApiContext, run_id: str) -> RunRecord:
    record = await api.services.registry.find(run_id)
    if record is None:
        raise run_not_found(run_id)
    return record


def _page(items: list[Any], offset: int, limit: int) -> list[Any]:
    return items[offset : offset + limit]


@router.post(
    "/runs",
    response_model=RunOut,
    responses={202: {"model": RunOut, "description": "Still running; poll GET /api/runs/{id}"}},
    summary="Start a backtest: 202 with the run, or 200 with the finished run if ?wait= allows",
)
async def start_run(
    api: ApiDep,
    body: RunIn,
    response: Response,
    wait: float = Query(0, ge=0, description="Seconds to wait for the run, at most the limit"),
) -> RunOut:
    max_wait = api.services.max_wait_s
    if wait > max_wait:
        raise invalid_request("wait", f"wait must be at most {max_wait:g} seconds")
    record = await _start(api, body)
    finished = await api.services.jobs.submit(api.services.backtests.run(record), wait)
    response.status_code = 200 if finished else 202
    return run_out(record)


@router.get("/runs", response_model=RunListOut, summary="Find saved runs, filtered, sorted, paged")
async def list_runs(
    api: ApiDep,
    symbol: str | None = None,
    timeframe: str | None = None,
    strategy: str | None = None,
    status: str | None = None,
    min_round_trips: int | None = None,
    sort: str = "created",
    descending: bool = True,
    limit: int = 20,
    offset: int = 0,
) -> RunListOut:
    query = RunQuery(
        symbol=symbol,
        timeframe=timeframe,
        strategy=strategy,
        status=status,
        min_round_trips=min_round_trips,
        sort=sort,
        descending=descending,
        limit=limit,
        offset=offset,
    )
    rows, total = await api.list_runs.execute(query)
    return run_list_out(rows, total, query.offset, query.limit)


@router.get(
    "/runs/compare",
    response_model=CompareOut,
    summary="Compare 2 to 10 runs by id: metrics side by side and what differs",
)
async def compare_runs(
    api: ApiDep,
    ids: str = Query(description="Comma-separated run ids, for example r-1a2b3c4d, r-5e6f7a8b"),
) -> CompareOut:
    run_ids = [part.strip() for part in ids.split(",") if part.strip()]
    return compare_out(await api.compare.execute(run_ids))


@router.get("/runs/{run_id}", response_model=RunOut, summary="One run: status, metrics, request")
async def get_run(
    api: ApiDep,
    run_id: str,
    include_code: bool = Query(False, description="Add the strategy code to the request"),
) -> RunOut:
    return run_out(await _record(api, run_id), include_code)


@router.get(
    "/runs/{run_id}/trades",
    response_model=TradesPage,
    summary="Round trips of a run, paged",
)
async def get_trades(
    api: ApiDep,
    run_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX),
) -> TradesPage:
    record = await _record(api, run_id)
    return TradesPage(
        run_id=run_id,
        total=len(record.round_trips),
        offset=offset,
        limit=limit,
        items=_page(record.round_trips, offset, limit),
    )


@router.get("/runs/{run_id}/orders", response_model=OrdersPage, summary="Orders of a run, paged")
async def get_orders(
    api: ApiDep,
    run_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX),
) -> OrdersPage:
    record = await _record(api, run_id)
    return OrdersPage(
        run_id=run_id,
        total=len(record.orders),
        offset=offset,
        limit=limit,
        items=_page(record.orders, offset, limit),
    )


@router.get("/runs/{run_id}/fills", response_model=FillsPage, summary="Fills of a run, paged")
async def get_fills(
    api: ApiDep,
    run_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX),
) -> FillsPage:
    record = await _record(api, run_id)
    return FillsPage(
        run_id=run_id,
        total=len(record.fills),
        offset=offset,
        limit=limit,
        items=_page(record.fills, offset, limit),
    )


@router.get("/runs/{run_id}/logs", response_model=LogsPage, summary="Strategy log lines, paged")
async def get_logs(
    api: ApiDep,
    run_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX),
) -> LogsPage:
    record = await _record(api, run_id)
    return LogsPage(
        run_id=run_id,
        total=len(record.logs),
        offset=offset,
        limit=limit,
        items=_page(record.logs, offset, limit),
    )


@router.get(
    "/runs/{run_id}/equity",
    response_model=EquityOut,
    summary="Equity curve of a run and the buy-and-hold benchmark, downsampled",
)
async def get_equity(
    api: ApiDep, run_id: str, points: int = Query(POINTS_DEFAULT, ge=POINTS_MIN, le=POINTS_MAX)
) -> EquityOut:
    record = await _record(api, run_id)
    curve = record.equity_curve
    req = record.request
    benchmark: list[EquityPoint] = []
    if curve:
        step = TIMEFRAME_MS[req.timeframe]
        stored = api.services.market.read_stored(
            req.symbol, req.timeframe, curve[0].time, curve[-1].time + step
        )
        closes = {candle.t: candle.c for candle in stored}
        held = buy_and_hold([p.time for p in curve], closes, req.initial_quote)
        benchmark = [EquityPoint(time=t, equity=value) for t, value in held]
    picks = downsample_indices([float(p.equity) for p in curve], points)
    return EquityOut(
        run_id=run_id,
        total=len(curve),
        points=[curve[i] for i in picks],
        benchmark=[benchmark[i] for i in picks if i < len(benchmark)],
    )


@router.get(
    "/runs/{run_id}/report",
    response_model=ReportOut,
    summary="Full metrics of a run (all groups, long and short) and its guard block",
)
async def get_report(api: ApiDep, run_id: str) -> ReportOut:
    record = await _record(api, run_id)
    metrics = record.metrics
    guard = GuardOut(
        holdout=api.guard.holdout_state(record),
        attempts=None if metrics is None else metrics.attempts,
        deflated_sharpe=None if metrics is None else metrics.deflated_sharpe,
        psr=None if metrics is None else metrics.psr,
        t_stat=None if metrics is None else metrics.t_stat,
        return_ci_low_pct=None if metrics is None else metrics.return_ci_low_pct,
        return_ci_high_pct=None if metrics is None else metrics.return_ci_high_pct,
    )
    return ReportOut(
        run_id=run_id,
        status=str(record.status),
        metrics=metrics,
        guard=guard,
        notices=notice_out(record.notices),
    )


@router.post(
    "/runs/{run_id}/holdout",
    response_model=HoldoutOut,
    summary="Check a done backtest on the hidden holdout data; each call counts as a look",
)
async def validate_on_holdout(api: ApiDep, run_id: str) -> HoldoutOut:
    check = await api.holdout.execute(run_id)
    return HoldoutOut(
        run_id=check.source.run_id,
        holdout_run_id=check.holdout.run_id,
        cutoff=check.cutoff,
        looks=check.looks,
        in_sample=metrics_out(check.source.metrics),
        holdout=metrics_out(check.holdout.metrics),
        warnings=check.warnings,
        notices=notice_out(check.notices),
    )
