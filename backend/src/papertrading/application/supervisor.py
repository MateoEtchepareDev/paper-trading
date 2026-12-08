"""Supervisor sessions (F33): the qualification of their strategies at start, and the child runs
they start and stop under their limits.

A child is an ordinary live run (F16) with a parent: it is funded from the session's sub-wallet,
and its start and stop are saved with the session in one transaction (see LiveControl). The
checks here are the session's limits; the mechanics live in LiveControl and AgentRun.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol

from papertrading.application.agents import AgentService, AllowRequest
from papertrading.application.guard import GuardService
from papertrading.application.live_control import LiveControl, RunView, StartRequest, StopResult
from papertrading.application.ports import RunQuery, RunRow
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import ResolvedStrategy
from papertrading.domain.agent.limits import (
    DAY_MS_SUPERVISE,
    Allowed,
    ChildFacts,
    Refusal,
    check_child_start,
    check_child_stop,
    find_allowed,
    normalize_params,
)
from papertrading.domain.agent.session import KIND_SUPERVISE, Status
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error
from papertrading.domain.live.risk import RiskStops, validate_stops

_KIND_BACKTEST = "backtest"
_SEARCH_LIMIT = 200


class Clock(Protocol):
    def __call__(self) -> int: ...


class StrategyLookup(Protocol):
    async def resolve(self, ref: str) -> ResolvedStrategy: ...


@dataclass(frozen=True, slots=True)
class Qualification:
    """Whether one saved version may start in a supervisor session on the given symbols."""

    name: str
    version: int
    qualified: bool
    cause: str  # empty when qualified; else CAUSE_NO_BACKTEST, CAUSE_WARNINGS or CAUSE_HOLDOUT
    reason: str  # the strategy_not_qualified hint when refused; empty when qualified
    run_id: str | None  # the finished backtest that qualifies it


@dataclass(frozen=True, slots=True)
class ChildRequest:
    strategy: str
    version: int | None  # None: the allowed strategy's only version
    quote: Decimal
    symbol: str | None = None
    params: dict[str, object] = field(default_factory=dict[str, object])
    stops: RiskStops = field(default_factory=RiskStops)
    base: Decimal | None = None  # a base amount is refused: a child is funded from the quote only
    code: str | None = None  # source code is refused: a supervisor starts saved versions only


# Why a version does not qualify: a stable code for the web, and the sentence for the refusal.
CAUSE_NO_BACKTEST = "no_backtest"
CAUSE_WARNINGS = "warnings"
CAUSE_HOLDOUT = "holdout_unchecked"
_CAUSE_TEXT = {
    CAUSE_NO_BACKTEST: "no finished backtest on the session's symbols without guard warnings",
    CAUSE_WARNINGS: "every finished backtest on one of the session's symbols has guard warnings",
    CAUSE_HOLDOUT: "the holdout is on and this version has not been checked on it",
}


def _rule(symbols: Sequence[str]) -> str:
    """What a version must have to start in a supervisor session: the reason for a refusal."""
    return (
        "the version needs a finished backtest on one of "
        f"{', '.join(symbols)} with no guard warnings; with the holdout on, the holdout must "
        "be checked too (validate_on_holdout)"
    )


def _not_qualified(ref: str, symbols: Sequence[str], cause: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="strategy_not_qualified",
            message=f"{ref} is not qualified for this session: {_CAUSE_TEXT[cause]}.",
            hint=_rule(symbols),
            location="strategies",
        )
    )


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d")


def _summary(row: RunRow) -> dict[str, str]:
    return {
        "run_id": row.run_id,
        "symbol": row.symbol,
        "timeframe": row.timeframe,
        "return_pct": _number(row.total_return_pct),
        "max_drawdown_pct": _number(row.max_drawdown_pct),
        "sharpe": _number(row.sharpe),
        "round_trips": "-" if row.round_trips is None else str(row.round_trips),
        "period": f"{_day(row.start)} to {_day(row.end)}",
    }


class Supervisor:
    """What a supervisor session does beyond its trades: qualify its strategies, start and stop
    its children, and show the backtest behind each allowed strategy."""

    def __init__(
        self,
        agents: AgentService,
        live: LiveControl,
        strategies: StrategyLookup,
        registry: RunRegistry,
        guard: GuardService,
        clock: Clock,
    ) -> None:
        self._agents = agents
        self._live = live
        self._strategies = strategies
        self._registry = registry
        self._guard = guard
        self._clock = clock

    # Qualification, at the session's start

    async def qualify(
        self, entries: Sequence[AllowRequest], symbols: tuple[str, ...]
    ) -> tuple[Allowed, ...]:
        seen: set[tuple[str, int]] = set()
        out: list[Allowed] = []
        for entry in entries:
            key = (entry.name, entry.version)
            if key in seen:
                raise DomainError(
                    ErrorInfo(
                        code="invalid_request",
                        message=f"{entry.name}@{entry.version} is listed twice.",
                        hint="list each strategy version once",
                        location="strategies",
                    )
                )
            seen.add(key)
            out.append(await self._qualify_one(entry, symbols))
        return tuple(out)

    async def _search(
        self, name: str, version: int, symbols: Sequence[str]
    ) -> tuple[RunRow | None, str]:
        """The finished backtest that qualifies a version, or None with its cause code."""
        rows, _ = await self._registry.search(
            RunQuery(strategy=name, status="done", limit=_SEARCH_LIMIT)
        )
        holdout = self._guard.holdout_pct() > 0
        cause = CAUSE_NO_BACKTEST
        for row in rows:
            if row.strategy_version != version or row.symbol not in symbols:
                continue
            if row.total_return_pct is None:
                continue
            record = await self._registry.find(row.run_id)
            if record is None or record.kind != _KIND_BACKTEST:
                continue
            # The holdout notices (holdout_off, holdout_unchecked) are not guard warnings here: the
            # holdout has its own rule below. Counting them made every version unqualified while
            # the holdout is off (found by the F35 e2e).
            if any(not n.code.startswith("holdout_") for n in record.notices):
                if cause == CAUSE_NO_BACKTEST:
                    cause = CAUSE_WARNINGS
                continue
            if holdout and self._guard.holdout_state(record) != "checked":
                cause = CAUSE_HOLDOUT
                continue
            return row, ""
        return None, cause

    async def _qualify_one(self, entry: AllowRequest, symbols: tuple[str, ...]) -> Allowed:
        ref = f"{entry.name}@{entry.version}"
        await self._strategies.resolve(ref)  # the version must be saved: code is never passed
        row, cause = await self._search(entry.name, entry.version, symbols)
        if row is None:
            raise _not_qualified(ref, symbols, cause)
        return Allowed(
            name=entry.name,
            version=entry.version,
            ranges=dict(entry.ranges),
            summary=_summary(row),
        )

    async def qualification(
        self, versions: Sequence[tuple[str, int]], symbols: tuple[str, ...]
    ) -> list[Qualification]:
        """Every given saved version with the same test a start applies (no admin needed)."""
        out: list[Qualification] = []
        for name, version in versions:
            row, cause = await self._search(name, version, symbols)
            out.append(
                Qualification(
                    name=name,
                    version=version,
                    qualified=row is not None,
                    cause="" if row is not None else cause,
                    reason="" if row is not None else _rule(symbols),
                    run_id=None if row is None else row.run_id,
                )
            )
        return out

    # Children

    async def start_child(self, agent_id: str, req: ChildRequest) -> RunView:
        view = await self._agents.view(agent_id)
        config = view.record.config
        if config.kind != KIND_SUPERVISE:
            raise DomainError(
                ErrorInfo(
                    code="not_a_supervisor",
                    message=f"{agent_id} is a trade session; it starts no child runs.",
                    hint="only a supervisor session starts child runs",
                    location="agent_id",
                )
            )
        status = view.record.state.status
        if status != Status.RUNNING:
            code = "agent_paused" if status == Status.PAUSED else "agent_stopped"
            raise DomainError(
                ErrorInfo(
                    code=code,
                    message=f"{agent_id} is {status}; it starts no child runs.",
                    hint="resume the session first" if status == Status.PAUSED else "",
                    location="agent_id",
                )
            )
        symbol = (req.symbol or config.symbols[0]).upper()
        if req.code is not None:
            refusal = Refusal(
                limit="strategy",
                current="code",
                allowed="the session's saved strategy versions",
                message="supervisors start saved strategy versions only",
                hint="pass strategy as name@version of an allowed strategy",
            )
            await self._agents.refuse(agent_id, refusal)
            raise refusal.error()
        version = req.version
        if version is None:
            versions = sorted(a.version for a in config.allowed if a.name == req.strategy)
            if not versions:
                refusal = Refusal(
                    limit="strategy",
                    current=req.strategy,
                    allowed="the session's allowed strategies",
                    message=f"{req.strategy} is not an allowed strategy of this session",
                    hint="start one of the allowed strategies listed in the session",
                )
                await self._agents.refuse(agent_id, refusal)
                raise refusal.error()
            if len(versions) > 1:
                raise shape_error(
                    "version",
                    f"{req.strategy} has {len(versions)} allowed versions "
                    f"({', '.join(str(v) for v in versions)}); give version or name@version",
                )
            version = versions[0]
        allowed = find_allowed(config.allowed, req.strategy, version)
        params = normalize_params(req.params, allowed) if allowed is not None else dict(req.params)
        facts = ChildFacts(
            session_symbols=config.symbols,
            symbol=symbol,
            base=req.base,
            quote=req.quote,
            free=self._agents.free_quote(agent_id),
            running=self._live.running_children(agent_id),
            starts_today=self._live.starts_since(agent_id, self._clock() - DAY_MS_SUPERVISE),
            allowed=allowed,
            name=req.strategy,
            version=version,
            params=params,
            min_quote=self._agents.min_quote(symbol),
        )
        refusal = check_child_start(config.supervisor, facts)
        if refusal is not None:
            await self._agents.refuse(agent_id, refusal)
            raise refusal.error()
        if allowed is None:  # check_child_start refuses an unknown strategy first
            raise DomainError(ErrorInfo(code="strategy_not_allowed", message="not allowed"))
        validate_stops(req.stops)
        _check_percent_units(req.stops)
        resolved = await self._strategies.resolve(allowed.ref())
        return await self._live.start(
            StartRequest(
                symbol=symbol,
                timeframe=allowed.summary.get("timeframe", config.timeframe),
                quote=req.quote,
                code=resolved.code,
                label=allowed.ref(),
                params=params,
                stops=req.stops,
                parent_agent_id=agent_id,
            )
        )

    async def stop_child(self, agent_id: str, run_id: str, close: bool) -> StopResult:
        """Stop one of the session's own children, once it has run for min_run_hours. A child
        that is not the session's is refused: the session's scope is its own children only."""
        view = await self._agents.view(agent_id)
        child = await self._live.view(run_id)
        if child.record.config.parent_agent_id != agent_id:
            refusal = Refusal(
                limit="scope",
                current=run_id,
                allowed=f"the child runs of {agent_id}",
                message=f"{run_id} is not a child run of this session",
                hint="list your children with get_children",
            )
            await self._agents.refuse(agent_id, refusal)
            raise refusal.error()
        if child.record.state.ended is not None:
            # AC8 run 4: a stopped child was "stopped" again and counted as this wake's stop.
            refusal = Refusal(
                limit="already_stopped",
                current=run_id,
                allowed="a running child",
                message=f"{run_id} is already stopped ({child.record.state.stop_reason})",
                hint="nothing to do for it; get_children lists the running children",
            )
            await self._agents.refuse(agent_id, refusal)
            raise refusal.error()
        refusal = check_child_stop(
            view.record.config.supervisor,
            child.record.config.created,
            self._clock(),
            risk_stop=False,
        )
        if refusal is not None:
            await self._agents.refuse(agent_id, refusal)
            raise refusal.error()
        return await self._live.stop(run_id, close)

    async def children(self, agent_id: str) -> list[RunView]:
        return await self._live.children(agent_id)

    async def backtest(self, agent_id: str, name: str, version: int) -> dict[str, str]:
        """The qualifying backtest of one allowed strategy of the session."""
        view = await self._agents.view(agent_id)
        found = find_allowed(view.record.config.allowed, name, version)
        if found is None:
            raise DomainError(
                ErrorInfo(
                    code="strategy_not_allowed",
                    message=f"{name}@{version} is not an allowed strategy of {agent_id}.",
                    hint="the allowed strategies are in the session briefing",
                    location="strategy",
                )
            )
        return dict(found.summary)


MIN_CHILD_PCT = Decimal("0.5")


def _check_percent_units(stops: RiskStops) -> None:
    """AC8 run 4: a model sent take_profit_pct=0.08 meaning 8%, and the child took profit at
    0.08% within 2 hours. Below 0.5 a child's stop is almost surely a fraction, not a percent."""
    for name, pct in (
        ("stop_loss_pct", stops.stop_loss_pct),
        ("take_profit_pct", stops.take_profit_pct),
    ):
        if pct is not None and pct < MIN_CHILD_PCT:
            raise shape_error(
                name,
                f"{name} is a percent: 3 means 3%, not 0.03. Give at least "
                f"{MIN_CHILD_PCT} (you gave {pct})",
            )
