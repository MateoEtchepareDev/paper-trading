"""Agent sessions (F31): start, list, read, the journal, equity and orders; stop, pause and resume
by the person; the person's loosening of limits and the max_agents setting (admin only)."""

import json
import time
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.paper import parse_decimal
from papertrading.adapters.inbound.rest.routes.live import FillOut, LiveRunOut, _fill_out, _run_out
from papertrading.adapters.inbound.rest.schemas import Body
from papertrading.adapters.inbound.rest.security import require_admin
from papertrading.application.agent_reports import AgentReports
from papertrading.application.agent_tokens import SCOPE_TOOLS, AgentTokens
from papertrading.application.agents import (
    AgentService,
    AgentView,
    AllowRequest,
    StartRequest,
    StopResult,
)
from papertrading.domain.agent.journal import check_decision
from papertrading.domain.agent.limits import parse_range
from papertrading.domain.agent.session import KIND_SUPERVISE, PERSON, utc_day_start
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal, shape_error
from papertrading.domain.models import Order

router = APIRouter()


class AllowIn(Body):
    strategy: str
    version: int
    ranges: dict[str, Any] = Field(default_factory=dict)


class StrategiesIn(Body):
    strategies: list[AllowIn]


class StartAgentIn(Body):
    symbols: list[str]
    quote: str
    timeframe: str | None = None
    instructions: str | None = None
    limits: dict[str, Any] | None = None
    take_profit_pct: str | None = None
    stop_below: dict[str, str] | None = None
    stop_above: dict[str, str] | None = None
    silent_pause: bool = True
    driver: str | None = None
    wake_timeout_s: int | None = None
    call_cap: int | None = None
    token_cap: int | None = None
    kind: str = "trade"
    strategies: list[AllowIn] | None = None
    min_run_hours: int | None = None
    max_starts_per_day: int | None = None
    max_children: int | None = None
    market: str = "spot"  # F25: spot, or futures (funded from the futures wallet)


class StopAgentIn(Body):
    close: bool = False


class DecisionIn(Body):
    action: str
    reasoning: str
    confidence: str | None = None
    next_check: str | None = None
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None


class LimitsIn(Body):
    limits: dict[str, Any]


class MaxAgentsIn(Body):
    max_agents: int


class MaxAgentsOut(BaseModel):
    max_agents: int


class AgentOut(BaseModel):
    agent_id: str
    status: str
    pause_reason: str | None
    stop_reason: str | None
    symbols: list[str]
    timeframe: str
    budget: str
    quote_asset: str
    instructions: str | None
    created: int
    ended: int | None
    equity: str | None
    pnl: str | None
    orders_left: int
    loss_left: str | None
    position_used_pct: str
    wakes: int
    pending: str | None
    limits: dict[str, str]
    positions: list[dict[str, str | None]]
    driver: str = "external"
    builtin: dict[str, Any] | None = None
    kind: str = "trade"
    allowed: list[dict[str, Any]] = []
    supervisor: dict[str, str] | None = None
    decisions_today: int = 0
    last_decision: int | None = None


class DecisionOut(BaseModel):
    decision_id: int
    time: int
    trigger: str
    action: str
    reasoning: str
    confidence: str | None
    next_check: str | None
    model: str | None
    driver: str
    orders_placed: list[int]
    orders_cancelled: list[int]
    refusals: list[dict[str, str]]
    tokens_in: int | None
    tokens_out: int | None
    briefing_hash: str | None
    briefing_text: str | None = None
    latency_ms: int | None = None
    model_calls: int = 0
    tool_calls: list[dict[str, str]] = []
    children: list[str] = []
    outcome: dict[str, str | bool | None] | None = None


class EquityOut(BaseModel):
    time: int
    equity: str


class EventOut(BaseModel):
    time: int
    kind: str
    detail: str


class OrderOut(BaseModel):
    order_id: int
    symbol: str
    side: str
    type: str
    status: str
    time: int
    orig_qty: str
    executed_qty: str
    price: str | None
    stop_price: str | None
    source: str


class StopOut(BaseModel):
    agent: AgentOut
    released: dict[str, str]


def _agents(api: ApiContext) -> AgentService:
    agents = api.services.agents
    if agents is None:
        raise DomainError(
            ErrorInfo(
                code="agents_unavailable",
                message="Agent sessions are not configured.",
                hint="start the app with its database",
            )
        )
    return agents


def _reports(api: ApiContext) -> AgentReports:
    reports = api.reports
    if reports is None:
        raise DomainError(
            ErrorInfo(
                code="agents_unavailable",
                message="Agent reports are not configured.",
                hint="start the app with its database",
            )
        )
    return reports


def _builtin(api: ApiContext, agent_id: str) -> dict[str, Any] | None:
    runner = api.services.runner
    return None if runner is None else runner.status(agent_id)


def _agent_out(view: AgentView) -> AgentOut:
    config = view.record.config
    state = view.record.state
    pnl = None if view.equity is None else fmt_decimal(view.equity - config.start_value)
    return AgentOut(
        driver=config.driver,
        kind=config.kind,
        supervisor=config.supervisor.describe() if config.kind == KIND_SUPERVISE else None,
        allowed=[
            {
                "strategy": entry.ref(),
                "ranges": {name: rng.describe() for name, rng in entry.ranges.items()},
                "summary": dict(entry.summary),
            }
            for entry in config.allowed
        ],
        agent_id=config.agent_id,
        status=state.status,
        pause_reason=state.pause_reason,
        stop_reason=state.stop_reason,
        symbols=list(config.symbols),
        timeframe=config.timeframe,
        budget=fmt_decimal(config.budget),
        quote_asset=config.quote_asset,
        instructions=config.instructions,
        created=config.created,
        ended=state.ended,
        equity=None if view.equity is None else fmt_decimal(view.equity),
        pnl=pnl,
        orders_left=view.orders_left,
        loss_left=None if view.loss_left is None else fmt_decimal(view.loss_left),
        position_used_pct=fmt_decimal(view.position_used_pct),
        wakes=state.wakes,
        pending=state.pending,
        limits=config.limits.describe(),
        positions=[
            {
                "symbol": p.symbol,
                "quantity": fmt_decimal(p.quantity),
                "avg_entry": None if p.avg_entry is None else fmt_decimal(p.avg_entry),
                "value": None if p.value is None else fmt_decimal(p.value),
                "unrealised": None if p.unrealised is None else fmt_decimal(p.unrealised),
            }
            for p in view.positions
        ],
    )


def _stop_out(result: StopResult) -> StopOut:
    return StopOut(
        agent=_agent_out(result.view),
        released={a: fmt_decimal(v) for a, v in sorted(result.released.items())},
    )


def _order_out(order: Order) -> OrderOut:
    return OrderOut(
        order_id=order.order_id,
        symbol=order.symbol,
        side=str(order.side),
        type=str(order.type),
        status=str(order.status),
        time=order.time,
        orig_qty=fmt_decimal(order.orig_qty),
        executed_qty=fmt_decimal(order.executed_qty),
        price=None if order.price is None else fmt_decimal(order.price),
        stop_price=None if order.stop_price is None else fmt_decimal(order.stop_price),
        source=str(order.source),
    )


def _decision_out(record: Any) -> DecisionOut:
    return DecisionOut(
        decision_id=record.decision_id,
        time=record.time,
        trigger=record.trigger,
        action=record.action,
        reasoning=record.reasoning,
        confidence=None if record.confidence is None else fmt_decimal(record.confidence),
        next_check=record.next_check,
        model=record.model,
        driver=record.driver,
        orders_placed=list(record.orders_placed),
        orders_cancelled=list(record.orders_cancelled),
        refusals=[dict(r) for r in record.refusals],
        tokens_in=record.tokens_in,
        tokens_out=record.tokens_out,
        briefing_hash=record.briefing_hash,
        briefing_text=record.briefing_text,
        latency_ms=record.latency_ms,
        model_calls=record.model_calls,
        tool_calls=_tool_calls(record.tool_calls),
        children=list(record.children),
        outcome=_outcome_out(record.outcome),
    )


def _tool_calls(raw: str | None) -> list[dict[str, str]]:
    try:
        rows: Any = json.loads(raw or "[]")
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    return [{k: str(v) for k, v in row.items()} for row in rows if isinstance(row, dict)]  # pyright: ignore[reportUnknownVariableType,reportUnknownMemberType,reportUnknownArgumentType]


def _outcome_out(outcome: Any) -> dict[str, str | bool | None] | None:
    if outcome is None:
        return None
    return {
        "pnl": None if outcome.pnl is None else fmt_decimal(outcome.pnl),
        "move_1h": None if outcome.move_1h is None else fmt_decimal(outcome.move_1h),
        "move_4h": None if outcome.move_4h is None else fmt_decimal(outcome.move_4h),
        "hit_1h": outcome.hit_1h,
        "hit_4h": outcome.hit_4h,
    }


def _stop_levels(raw: dict[str, str] | None, name: str) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for symbol, value in (raw or {}).items():
        level = parse_decimal(name, value)
        if level is None:
            raise shape_error(name, f"{name} must name a price for {symbol}")
        out[symbol.upper()] = level
    return out


async def _with_day(api: ApiContext, out: AgentOut) -> AgentOut:
    """Decisions since 00:00 UTC and the time of the last decision, from the journal."""
    rows = await _agents(api).decisions(out.agent_id, 200, 0)
    day = utc_day_start(int(time.time() * 1000))
    out.decisions_today = sum(1 for r in rows if r.time >= day)
    out.last_decision = rows[0].time if rows else None
    return out


@router.get("/agents", response_model=list[AgentOut], summary="Agent sessions, newest first")
async def list_agents(api: ApiDep, limit: int = Query(20, ge=1, le=100)) -> list[AgentOut]:
    views = await _agents(api).sessions(limit)
    return [await _with_day(api, _agent_out(v)) for v in views]


@router.post("/agents", response_model=AgentOut, summary="Start an agent session")
async def start_agent(api: ApiDep, body: StartAgentIn) -> AgentOut:
    quote = parse_decimal("quote", body.quote)
    if quote is None:
        raise shape_error("quote", "quote is required")
    request = StartRequest(
        symbols=body.symbols,
        quote=quote,
        timeframe=body.timeframe,
        kind=body.kind,
        allowed=_allowed(body.strategies),
        min_run_hours=body.min_run_hours,
        max_starts_per_day=body.max_starts_per_day,
        max_children=body.max_children,
        market=body.market,
        instructions=body.instructions,
        limits=body.limits,
        take_profit_pct=parse_decimal("take_profit_pct", body.take_profit_pct),
        stop_below=_stop_levels(body.stop_below, "stop_below"),
        stop_above=_stop_levels(body.stop_above, "stop_above"),
        silent_pause=body.silent_pause,
        by=PERSON,
        driver=body.driver,
        wake_timeout_s=body.wake_timeout_s,
        call_cap=body.call_cap,
        token_cap=body.token_cap,
    )
    out = _agent_out(await _agents(api).start(request))
    out.builtin = _builtin(api, out.agent_id)
    return await _with_day(api, out)


class PauseAllOut(BaseModel):
    paused: int
    agents: list[str]


@router.post(
    "/agents/pause-all",
    response_model=PauseAllOut,
    dependencies=[Depends(require_admin)],
    summary="Pause every running agent session (admin, reason person)",
)
async def pause_all_agents(api: ApiDep) -> PauseAllOut:
    service = _agents(api)
    paused: list[str] = []
    for view in await service.sessions(500):
        if view.record.state.status != "running":
            continue
        try:
            await service.pause(view.record.config.agent_id, PERSON)
        except DomainError:
            continue
        paused.append(view.record.config.agent_id)
    return PauseAllOut(paused=len(paused), agents=paused)


class QualificationOut(BaseModel):
    name: str
    version: int
    qualified: bool
    cause: str  # "" when qualified; else no_backtest, warnings or holdout_unchecked
    reason: str  # the start's hint for a version that does not qualify; "" when qualified
    run_id: str | None


@router.get(
    "/agents/qualification",
    response_model=list[QualificationOut],
    summary="Saved strategy versions and whether a supervisor may start them on the symbols",
)
async def agent_qualification(
    api: ApiDep, symbols: str = Query(..., min_length=1, max_length=200)
) -> list[QualificationOut]:
    supervisor = api.services.supervisor
    if supervisor is None:
        raise DomainError(
            ErrorInfo(
                code="agents_unavailable",
                message="Supervisor sessions are not configured.",
                hint="start the app with its database",
            )
        )
    wanted = tuple(part.strip().upper() for part in symbols.split(",") if part.strip())
    if not wanted:
        raise shape_error("symbols", "symbols must name at least one symbol")
    versions: list[tuple[str, int]] = []
    for summary in await api.services.strategies.summaries():
        for version in await api.services.strategies.versions(summary.name):
            versions.append((summary.name, version.version))
    rows = await supervisor.qualification(versions, wanted)
    return [
        QualificationOut(
            name=r.name,
            version=r.version,
            qualified=r.qualified,
            cause=r.cause,
            reason=r.reason,
            run_id=r.run_id,
        )
        for r in rows
    ]


@router.get("/agents/{agent_id}", response_model=AgentOut, summary="One agent session")
async def get_agent(api: ApiDep, agent_id: str) -> AgentOut:
    out = _agent_out(await _agents(api).view(agent_id))
    out.builtin = _builtin(api, agent_id)
    return await _with_day(api, out)


@router.get(
    "/agents/{agent_id}/journal",
    response_model=list[DecisionOut],
    summary="Decision journal, newest first",
)
async def agent_journal(
    api: ApiDep,
    agent_id: str,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[DecisionOut]:
    rows = await _agents(api).decisions(agent_id, limit, offset)
    return [_decision_out(r) for r in rows]


@router.get(
    "/agents/{agent_id}/report",
    summary="Evaluation of one session: metrics, decisions, baselines, cost, warnings",
)
async def agent_report(
    api: ApiDep,
    agent_id: str,
    baseline_strategy: str | None = Query(None, max_length=120),
) -> dict[str, Any]:
    return await _reports(api).report(agent_id, baseline_strategy)


@router.get("/agents/{agent_id}/equity", response_model=list[EquityOut], summary="Equity points")
async def agent_equity(api: ApiDep, agent_id: str) -> list[EquityOut]:
    points = await _agents(api).equity_points(agent_id)
    return [EquityOut(time=p.time, equity=fmt_decimal(p.equity)) for p in points]


@router.get("/agents/{agent_id}/events", response_model=list[EventOut], summary="Session events")
async def agent_events(api: ApiDep, agent_id: str) -> list[EventOut]:
    events = await _agents(api).events(agent_id)
    return [EventOut(time=e.time, kind=e.kind, detail=e.detail) for e in events]


@router.get("/agents/{agent_id}/orders", response_model=list[OrderOut], summary="Orders")
async def agent_orders(
    api: ApiDep,
    agent_id: str,
    status: str = Query("open", pattern="^(open|history)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[OrderOut]:
    orders = await _agents(api).orders(agent_id, status, None, limit, offset)
    return [_order_out(o) for o in orders]


@router.get(
    "/agents/{agent_id}/fills",
    response_model=list[FillOut],
    summary="Fills of the session's orders",
)
async def agent_fills(
    api: ApiDep,
    agent_id: str,
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[FillOut]:
    fills = await _agents(api).fills(agent_id, None, limit, offset)
    return [_fill_out(f) for f in fills]


@router.post("/agents/{agent_id}/stop", response_model=StopOut, summary="Stop a session")
async def stop_agent(api: ApiDep, agent_id: str, body: StopAgentIn) -> StopOut:
    return _stop_out(await _agents(api).stop(agent_id, body.close))


@router.post(
    "/agents/{agent_id}/futures/close",
    response_model=StopOut,
    dependencies=[Depends(require_admin)],
    summary="Close a stopped futures session's leftover positions at market (admin, person only)",
)
async def close_agent_futures(api: ApiDep, agent_id: str) -> StopOut:
    return _stop_out(await _agents(api).close_futures(agent_id))


@router.post("/agents/{agent_id}/pause", response_model=AgentOut, summary="Pause a session")
async def pause_agent(api: ApiDep, agent_id: str) -> AgentOut:
    return _agent_out(await _agents(api).pause(agent_id, PERSON))


@router.post("/agents/{agent_id}/resume", response_model=AgentOut, summary="Resume a session")
async def resume_agent(api: ApiDep, agent_id: str) -> AgentOut:
    return _agent_out(await _agents(api).resume(agent_id, PERSON))


@router.post(
    "/agents/{agent_id}/decisions",
    response_model=DecisionOut,
    summary="Log a decision for a session",
)
async def log_agent_decision(api: ApiDep, agent_id: str, body: DecisionIn) -> DecisionOut:
    data = check_decision(
        body.action,
        body.reasoning,
        body.confidence,
        body.next_check,
        body.model,
        body.tokens_in,
        body.tokens_out,
    )
    return _decision_out(await _agents(api).log_decision(agent_id, data))


@router.get(
    "/agents/{agent_id}/children",
    response_model=list[LiveRunOut],
    summary="A supervisor session's child runs",
)
async def agent_children(api: ApiDep, agent_id: str) -> list[LiveRunOut]:
    views = await _agents(api).children(agent_id)
    return [_run_out(view) for view in views]


@router.put(
    "/agents/{agent_id}/strategies",
    response_model=AgentOut,
    dependencies=[Depends(require_admin)],
    summary="Change a supervisor's allowed strategies (admin, journaled)",
)
async def set_agent_strategies(api: ApiDep, agent_id: str, body: StrategiesIn) -> AgentOut:
    view = await _agents(api).set_allowed(agent_id, _allowed(body.strategies))
    out = _agent_out(view)
    out.builtin = _builtin(api, agent_id)
    return out


def _allowed(entries: list[AllowIn] | None) -> list[AllowRequest]:
    return [
        AllowRequest(
            name=entry.strategy.partition("@")[0],
            version=entry.version,
            ranges={name: parse_range(name, value) for name, value in entry.ranges.items()},
        )
        for entry in entries or []
    ]


@router.put(
    "/agents/{agent_id}/limits",
    response_model=AgentOut,
    dependencies=[Depends(require_admin)],
    summary="Change a session's limits (admin: may loosen)",
)
async def loosen_agent(api: ApiDep, agent_id: str, body: LimitsIn) -> AgentOut:
    return _agent_out(await _agents(api).loosen(agent_id, body.limits))


@router.put(
    "/settings/max-agents",
    response_model=MaxAgentsOut,
    dependencies=[Depends(require_admin)],
    summary="Set how many agent sessions may run at once (admin)",
)
async def set_max_agents(api: ApiDep, body: MaxAgentsIn) -> MaxAgentsOut:
    return MaxAgentsOut(max_agents=_agents(api).set_max_agents(body.max_agents))


class TokenOut(BaseModel):
    agent_id: str
    token: str
    tools: list[str]


class RevokedOut(BaseModel):
    agent_id: str
    revoked: int


def _tokens(api: ApiContext) -> AgentTokens:
    tokens = api.services.agent_tokens
    if tokens is None:
        raise DomainError(
            ErrorInfo(
                code="agents_unavailable",
                message="Agent sessions are not configured.",
                hint="start the app with its database",
            )
        )
    return tokens


@router.post(
    "/agents/{agent_id}/tokens",
    response_model=TokenOut,
    dependencies=[Depends(require_admin)],
    summary="Issue a session token for an external driver (admin); shown once, stored hashed",
)
def issue_agent_token(api: ApiDep, agent_id: str) -> TokenOut:
    token = _tokens(api).issue(agent_id)
    return TokenOut(agent_id=agent_id, token=token, tools=sorted(SCOPE_TOOLS))


@router.delete(
    "/agents/{agent_id}/tokens",
    response_model=RevokedOut,
    dependencies=[Depends(require_admin)],
    summary="Revoke every token of a session (admin)",
)
def revoke_agent_tokens(api: ApiDep, agent_id: str) -> RevokedOut:
    return RevokedOut(agent_id=agent_id, revoked=_tokens(api).revoke(agent_id))
