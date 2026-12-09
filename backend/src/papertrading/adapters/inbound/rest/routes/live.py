"""Live runs (any user): start, list, watch and stop. The run limit changes with the admin token."""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.paper import parse_decimal
from papertrading.adapters.inbound.rest.schemas import Body
from papertrading.adapters.inbound.rest.security import require_admin
from papertrading.application.live_control import LiveControl, RunView, StartRequest
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal, shape_error
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import Fill, Order

router = APIRouter()


class StartLiveIn(Body):
    symbol: str
    timeframe: str
    quote: str
    strategy: str | None = None
    code: str | None = None
    base: str | None = None
    params: dict[str, Any] | None = None
    seed: int = 0
    stop_loss_pct: str | None = None
    take_profit_pct: str | None = None
    stop_below: str | None = None
    stop_above: str | None = None
    market: str = "spot"  # F25: spot, or futures (live USDⓈ-M, virtual money)


class StopLiveIn(Body):
    close: bool = False


class LiveLimitIn(Body):
    max_live_runs: int


class LiveLimitOut(BaseModel):
    max_live_runs: int


class LiveRunOut(BaseModel):
    run_id: str
    status: str
    label: str
    symbol: str
    timeframe: str
    created: int
    ended: int | None
    start_value: str
    parent_agent_id: str | None = None  # the supervisor session a child run belongs to (F33)
    stop_loss_pct: str | None
    take_profit_pct: str | None
    stop_below: str | None
    stop_above: str | None
    current_value: str | None
    return_pct: str
    realized: str
    unrealized: str
    apr_pct: str | None
    max_drawdown_pct: float | None
    fills: int
    processed: int
    stops: list[str]
    stop_reason: str | None
    error: dict[str, Any] | None


class StopOut(BaseModel):
    run: LiveRunOut
    released: dict[str, str]


class EquityPointOut(BaseModel):
    time: int
    equity: str


class EventOut(BaseModel):
    time: int
    kind: str
    detail: str


class OrderOut(BaseModel):
    order_id: int
    side: str
    type: str
    status: str
    symbol: str
    time: int
    orig_qty: str
    executed_qty: str
    price: str | None
    stop_price: str | None
    source: str


class FillOut(BaseModel):
    trade_id: int
    order_id: int
    side: str
    price: str
    qty: str
    commission: str
    commission_asset: str
    time: int


def _live(api: ApiContext) -> LiveControl:
    live = api.services.live
    if live is None:
        raise DomainError(
            ErrorInfo(
                code="live_unavailable",
                message="Live runs are not configured.",
                hint="start the app with its database",
            )
        )
    return live


def _run_out(view: RunView) -> LiveRunOut:
    config = view.record.config
    state = view.record.state
    perf = view.performance
    return LiveRunOut(
        run_id=config.run_id,
        status=state.status,
        label=config.label,
        symbol=config.symbol,
        timeframe=config.timeframe,
        created=config.created,
        ended=state.ended,
        parent_agent_id=config.parent_agent_id,
        start_value=fmt_decimal(config.start_value),
        stop_loss_pct=_text(config.stops.stop_loss_pct),
        take_profit_pct=_text(config.stops.take_profit_pct),
        stop_below=_text(config.stops.stop_below),
        stop_above=_text(config.stops.stop_above),
        current_value=None if view.current_value is None else fmt_decimal(view.current_value),
        return_pct=fmt_decimal(perf.return_pct),
        realized=fmt_decimal(perf.realized),
        unrealized=fmt_decimal(perf.unrealized),
        apr_pct=None if perf.apr_pct is None else fmt_decimal(perf.apr_pct),
        max_drawdown_pct=perf.max_drawdown_pct,
        fills=perf.fills,
        processed=state.processed,
        stops=config.stops.describe(),
        stop_reason=state.stop_reason,
        error=None
        if state.error is None
        else {"code": state.error.code, "message": state.error.message, "hint": state.error.hint},
    )


def _order_out(order: Order) -> OrderOut:
    return OrderOut(
        order_id=order.order_id,
        side=str(order.side),
        type=str(order.type),
        status=str(order.status),
        symbol=order.symbol,
        time=order.time,
        orig_qty=fmt_decimal(order.orig_qty),
        executed_qty=fmt_decimal(order.executed_qty),
        price=None if order.price is None else fmt_decimal(order.price),
        stop_price=None if order.stop_price is None else fmt_decimal(order.stop_price),
        source=str(order.source),
    )


def _fill_out(fill: Fill) -> FillOut:
    return FillOut(
        trade_id=fill.trade_id,
        order_id=fill.order_id,
        side=str(fill.side),
        price=fmt_decimal(fill.price),
        qty=fmt_decimal(fill.qty),
        commission=fmt_decimal(fill.commission),
        commission_asset=fill.commission_asset,
        time=fill.time,
    )


def _text(value: Decimal | None) -> str | None:
    return None if value is None else fmt_decimal(value)


def _decimal_or_none(name: str, value: str | None) -> Decimal | None:
    return parse_decimal(name, value)


@router.post(
    "/live",
    response_model=LiveRunOut,
    status_code=201,
    summary="Start a live run: a saved strategy or code, on live prices with virtual money",
)
async def start_live(api: ApiDep, body: StartLiveIn) -> LiveRunOut:
    if (body.strategy is None) == (body.code is None):
        raise shape_error("strategy", "give exactly one of strategy or code")
    quote = parse_decimal("quote", body.quote)
    if quote is None:
        raise shape_error("quote", "quote is required")
    req = StartRequest(
        symbol=body.symbol.upper(),
        timeframe=body.timeframe,
        quote=quote,
        strategy=body.strategy,
        code=body.code,
        base=_decimal_or_none("base", body.base),
        params=body.params,
        seed=body.seed,
        market=body.market,
        stops=RiskStops(
            stop_loss_pct=_decimal_or_none("stop_loss_pct", body.stop_loss_pct),
            take_profit_pct=_decimal_or_none("take_profit_pct", body.take_profit_pct),
            stop_below=_decimal_or_none("stop_below", body.stop_below),
            stop_above=_decimal_or_none("stop_above", body.stop_above),
        ),
    )
    return _run_out(await _live(api).start(req))


@router.get("/live", response_model=list[LiveRunOut], summary="Live runs, newest first")
async def list_live(api: ApiDep, limit: int = Query(20, ge=1, le=100)) -> list[LiveRunOut]:
    return [_run_out(v) for v in await _live(api).runs(limit)]


@router.get("/live/{run_id}", response_model=LiveRunOut, summary="One live run")
async def get_live(api: ApiDep, run_id: str) -> LiveRunOut:
    return _run_out(await _live(api).view(run_id))


@router.get(
    "/live/{run_id}/equity", response_model=list[EquityPointOut], summary="Equity per candle"
)
async def live_equity(api: ApiDep, run_id: str) -> list[EquityPointOut]:
    view = await _live(api).view(run_id)
    return [EquityPointOut(time=p.time, equity=fmt_decimal(p.equity)) for p in view.equity]


@router.get("/live/{run_id}/fills", response_model=list[FillOut], summary="Fills, newest first")
async def live_fills(api: ApiDep, run_id: str) -> list[FillOut]:
    view = await _live(api).view(run_id)
    return [_fill_out(f) for f in reversed(view.fills)]


@router.get("/live/{run_id}/orders", response_model=list[OrderOut], summary="Open orders")
async def live_orders(api: ApiDep, run_id: str) -> list[OrderOut]:
    view = await _live(api).view(run_id)
    return [_order_out(o) for o in view.open_orders]


@router.get("/live/{run_id}/events", response_model=list[EventOut], summary="Run events")
async def live_events(api: ApiDep, run_id: str) -> list[EventOut]:
    view = await _live(api).view(run_id)
    return [EventOut(time=e.time, kind=e.kind, detail=e.detail) for e in reversed(view.events)]


@router.post("/live/{run_id}/stop", response_model=StopOut, summary="Stop a live run")
async def stop_live(api: ApiDep, run_id: str, body: StopLiveIn) -> StopOut:
    result = await _live(api).stop(run_id, body.close)
    return StopOut(
        run=_run_out(result.view),
        released={a: fmt_decimal(v) for a, v in result.released.items()},
    )


@router.put(
    "/settings/live-limit",
    response_model=LiveLimitOut,
    dependencies=[Depends(require_admin)],
    summary="Set how many live runs may run at once (admin)",
)
async def set_live_limit(api: ApiDep, body: LiveLimitIn) -> LiveLimitOut:
    value = _live(api).set_limit(body.max_live_runs)
    return LiveLimitOut(max_live_runs=value)
