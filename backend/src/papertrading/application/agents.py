"""Agent sessions (F31): start, stop, pause, resume, limits, the orders an agent places with its
`agent_id`, the decision journal, the wake-up pollers, and recovery at start-up.

A session reserves its budget from the spot wallet into its sub-wallet `agent:<id>`, exactly as an
F16 live run does, in one transaction with its row. The sessions and the live runs share
`max_live_runs`; `max_agents` caps the sessions. Stop returns the funds to spot.
"""

import asyncio
import contextlib
import hashlib
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Protocol

from papertrading.application.agent_run import AgentEnv, AgentRun, agent_key
from papertrading.application.candle_poller import CandlePoller, closed_time
from papertrading.application.futures_matching import FuturesLive, FuturesMatching
from papertrading.application.futures_requests import check_market, closing_request
from papertrading.application.futures_requests import service as futures_service
from papertrading.application.live_control import LiveControl, RunView
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import (
    TIMEFRAME_MS,
    AccountEventRow,
    AgentChange,
    AgentConfig,
    AgentRecord,
    AgentState,
    AgentStore,
    ClosedCandleSource,
    DecisionRecord,
    LedgerRow,
)
from papertrading.bots.params import REBALANCE, validate_bot_params
from papertrading.bots.rebalance import Setup, setup_from_params, setup_to_json
from papertrading.domain.agent.builtin import (
    DEFAULT_CALL_CAP,
    DEFAULT_TOKEN_CAP,
    DEFAULT_WAKE_TIMEOUT_S,
    MAX_WAKE_TIMEOUT_S,
    MIN_WAKE_TIMEOUT_S,
)
from papertrading.domain.agent.journal import DecisionInput, check_decision
from papertrading.domain.agent.limits import (
    DEFAULT_LIMITS,
    Allowed,
    Limits,
    ParamRange,
    Refusal,
    SupervisorLimits,
    check_allowed_list,
    loosen,
    supervisor_limits,
    tighten,
)
from papertrading.domain.agent.session import (
    DAY_MS,
    DEFAULT_TIMEFRAME,
    DRIVER_BUILTIN,
    DRIVER_EXTERNAL,
    DRIVER_REBALANCE,
    DRIVERS,
    KIND_SUPERVISE,
    KIND_TRADE,
    LLM,
    PERSON,
    REBALANCE_MAX_SYMBOLS,
    SUPERVISE_TIMEFRAME,
    PauseReason,
    Status,
    check_instructions,
    check_kind,
    check_symbols,
    check_timeframe,
    new_agent_id,
    utc_day_start,
)
from papertrading.domain.agent.session_briefing import DecisionLine, PositionLine, SessionFacts
from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.errors import (
    DomainError,
    ErrorInfo,
    fmt_decimal,
    shape_error,
    unknown_symbol_error,
)
from papertrading.domain.exchange.account import AccountState
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.exchange.book_matcher import MatcherState
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import PositionMode
from papertrading.domain.exchange.futures_account import PositionView
from papertrading.domain.exchange.positions import build_positions
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.live.events import EventKind, draft
from papertrading.domain.market.stocks import refuse_live
from papertrading.domain.models import (
    Candle,
    Fill,
    Order,
    OrderRequest,
    OrderSource,
    OrderStatus,
)

MARKET_FUTURES = "futures"
MAX_AGENTS_DEFAULT = 2
MAX_AGENTS_LIMIT = 50
_ALL_ROWS = 1_000_000
_HOUR_MS = 3_600_000
_ZERO = Decimal(0)
HUNDRED = Decimal(100)
REBALANCE_ORDERS_PER_HOUR = 60
_OPEN = (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)
_SINCE_LINES = 8


@dataclass(frozen=True, slots=True)
class AllowRequest:
    """One strategy a supervisor may run, as the caller wrote it: a saved version and the ranges
    of some of its parameters (the rest stay at the version's defaults)."""

    name: str
    version: int
    ranges: Mapping[str, ParamRange] = field(default_factory=dict[str, ParamRange])


class SupervisorPort(Protocol):
    """Qualifies the strategies of a supervisor session at its start (application/supervisor)."""

    async def qualify(
        self, entries: Sequence[AllowRequest], symbols: tuple[str, ...]
    ) -> tuple[Allowed, ...]: ...


@dataclass(frozen=True, slots=True)
class StartRequest:
    symbols: Sequence[str]
    quote: Decimal
    timeframe: str | None = None  # the kind's default when None: 15m, or 4h for supervisors
    instructions: str | None = None
    limits: Mapping[str, object] | None = None
    take_profit_pct: Decimal | None = None
    stop_below: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    stop_above: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    silent_pause: bool = True
    by: str = LLM
    driver: str | None = None
    rebalance: Mapping[str, object] | None = None
    wake_timeout_s: int | None = None
    call_cap: int | None = None
    token_cap: int | None = None
    kind: str = KIND_TRADE
    allowed: Sequence[AllowRequest] = ()
    min_run_hours: int | None = None
    max_starts_per_day: int | None = None
    max_children: int | None = None
    market: str = "spot"  # F25: "futures" funds the session from the futures wallet


class BuiltinDriver(Protocol):
    """The built-in driver as the service sees it: whether it can run, and the wake-up hook."""

    def usable(self) -> bool: ...

    def require(self) -> None:
        """Raise a DomainError when built-in sessions cannot start."""
        ...

    def wakeup(self, agent_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class Position:
    symbol: str
    quantity: Decimal
    avg_entry: Decimal | None
    last: Decimal | None
    value: Decimal | None
    unrealised: Decimal | None


@dataclass(frozen=True, slots=True)
class AgentView:
    record: AgentRecord
    equity: Decimal | None
    positions: tuple[Position, ...]
    orders_left: int
    loss_left: Decimal | None
    position_used_pct: Decimal
    decisions: tuple[DecisionRecord, ...]
    futures: tuple[PositionView, ...] = ()  # F25: the open legs of a futures session


@dataclass(frozen=True, slots=True)
class StopResult:
    view: AgentView
    released: dict[str, Decimal]


def _not_found(agent_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="agent_not_found",
            message=f"No agent session {agent_id}.",
            hint="list the sessions with get_agent",
            location="agent_id",
        )
    )


def _not_live(agent_id: str, status: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="agent_stopped",
            message=f"{agent_id} is {status}.",
            hint="start a new session",
            location="agent_id",
        )
    )


def _cap(code: str, message: str, hint: str) -> DomainError:
    return DomainError(ErrorInfo(code=code, message=message, hint=hint, location="agent_id"))


def _empty_account() -> AccountState:
    return AccountState(
        orders=[],
        fills=[],
        order_locks={},
        list_locks={},
        leg_allot={},
        next_order_id=1,
        next_trade_id=1,
        next_list_id=1,
    )


def _ledger(time: int, key: str, amounts: Mapping[str, Decimal], kind: str) -> list[LedgerRow]:
    sign = Decimal(1) if kind == "reserve" else Decimal(-1)
    return [
        LedgerRow(time, key, kind, asset, sign * amount, Decimal(0))
        for asset, amount in amounts.items()
        if amount > 0
    ]


def _wallet_of(state: AgentState) -> Wallet:
    wallet = Wallet()
    wallet.restore(
        {asset: free for asset, (free, _) in state.wallet.items()},
        {asset: locked for asset, (_, locked) in state.wallet.items()},
    )
    return wallet


def _check_stops(req: StartRequest, symbols: tuple[str, ...]) -> None:
    if req.take_profit_pct is not None and not (Decimal(0) < req.take_profit_pct < Decimal(100)):
        raise shape_error("take_profit_pct", "take_profit_pct must be above 0 and below 100")
    for name, levels in (("stop_below", req.stop_below), ("stop_above", req.stop_above)):
        for symbol, level in levels.items():
            if symbol.upper() not in symbols:
                raise shape_error(name, f"{name} names {symbol}, which is not a session symbol")
            if level <= 0:
                raise shape_error(name, f"{name} must be greater than 0")


def _check_levels(req: StartRequest, prices: Mapping[str, Decimal]) -> None:
    """A price level on the wrong side of the current price would fire at once: refuse it."""
    for symbol, level in req.stop_below.items():
        if level >= prices[symbol.upper()]:
            raise _level_error("stop_below", "under", prices[symbol.upper()])
    for symbol, level in req.stop_above.items():
        if level <= prices[symbol.upper()]:
            raise _level_error("stop_above", "above", prices[symbol.upper()])


def _level_error(name: str, side: str, price: Decimal) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="invalid_request",
            message=f"{name} is not {side} the current price",
            hint=f"{name} must be {side} the current price {fmt_decimal(price)}",
            location=name,
        )
    )


class _SymbolFeed:
    """One symbol's closed candles for one session. The poller calls it per symbol."""

    def __init__(self, run: AgentRun, symbol: str) -> None:
        self._run = run
        self.symbol = symbol

    @property
    def last_candle(self) -> int | None:
        return self._run.last_candle

    async def on_candles(self, candles: list[Candle], now: int) -> None:
        await self._run.on_candles(self.symbol, candles, now)


class AgentService:
    def __init__(
        self,
        paper: PaperBook,
        store: AgentStore,
        source: ClosedCandleSource,
        clock: Callable[[], int],
        live: LiveControl | None = None,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        supervisor: SupervisorPort | None = None,
    ) -> None:
        self._paper = paper
        self._store = store
        self._source = source
        self._clock = clock
        self._live = live
        self._sleep = sleep
        self._supervisor = supervisor
        if live is not None:
            live.attach_parent(self)
        self._runs: dict[str, AgentRun] = {}
        self._price_seen: dict[tuple[str, str], int] = {}  # last 1 m candle per session and symbol
        self._feeds: dict[str, list[_SymbolFeed]] = {}
        self._pollers: dict[tuple[str, str], CandlePoller] = {}
        self._poll_tasks: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._tasks: set[asyncio.Task[object]] = set()
        self._released: dict[str, dict[str, Decimal]] = {}
        self._hooked = False
        self._background = False
        self._driver: BuiltinDriver | None = None
        self._poll_hooks: list[Callable[[], Awaitable[None]]] = []
        self._futures: FuturesLive | None = None

    def attach_driver(self, driver: BuiltinDriver) -> None:
        self._driver = driver

    def attach_futures(self, futures: FuturesLive) -> None:
        """The live futures (F25) that futures sessions trade on and are funded from."""
        self._futures = futures

    def _futures_port(self) -> FuturesMatching:
        return futures_service(self._futures)

    def _is_futures(self, agent_id: str) -> bool:
        record = self._store.load(agent_id)
        return record is not None and record.config.market == MARKET_FUTURES

    def attach_supervisor(self, supervisor: SupervisorPort) -> None:
        self._supervisor = supervisor

    def live_run(self, agent_id: str) -> AgentRun | None:
        return self._runs.get(agent_id)

    def _wakeup(self, agent_id: str) -> None:
        if self._driver is not None:
            self._driver.wakeup(agent_id)

    # Limits on the number of sessions

    def max_agents(self) -> int:
        stored = self._store.get_max_agents()
        return MAX_AGENTS_DEFAULT if stored is None else stored

    def set_max_agents(self, value: int) -> int:
        if not (1 <= value <= MAX_AGENTS_LIMIT):
            raise shape_error("max_agents", f"max_agents must be from 1 to {MAX_AGENTS_LIMIT}")
        self._store.set_max_agents(value)
        return value

    def _check_caps(self) -> None:
        agents = self._store.count_active()
        if agents >= self.max_agents():
            raise _cap(
                "agents_limit",
                f"{agents} agent sessions are active; the limit is {self.max_agents()}.",
                "stop one with stop_agent first, or ask the person to raise max_agents",
            )
        if self._live is None:
            return
        live_runs = len(self._live.running_ids)
        limit = self._live.limit()
        if live_runs + agents >= limit:
            raise _cap(
                "live_limit",
                f"{live_runs} live runs and {agents} agent sessions share the limit of {limit}.",
                "stop a live run or an agent session first",
            )

    # Lifecycle

    async def start(self, req: StartRequest) -> AgentView:
        await self._ready()
        kind = check_kind(req.kind)
        default = SUPERVISE_TIMEFRAME if kind == KIND_SUPERVISE else DEFAULT_TIMEFRAME
        market = check_market(req.market)
        setup = _rebalance_setup(req)
        if market == MARKET_FUTURES and (kind != KIND_TRADE or setup is not None):
            raise shape_error("market", "a futures session is a trade session, not a supervisor")
        if setup is None:
            symbols = check_symbols(req.symbols)
            # The kind gives the default (4 h for supervisors); a requested timeframe is as given.
            timeframe = check_timeframe(req.timeframe or default)
            budget = req.quote
        else:
            symbols = check_symbols(setup.symbols, REBALANCE_MAX_SYMBOLS)
            timeframe = setup.timeframe
            budget = setup.investment
        if budget <= 0:
            raise shape_error("quote", "quote must be greater than 0")
        instructions = check_instructions(req.instructions)
        limits = _limits_for(req) if setup is None else _rebalance_limits(_limits_for(req))
        for symbol in symbols:
            refuse_live(self._paper.symbols.get(symbol))
        _check_stops(req, symbols)
        quote_asset = self._quote_asset(symbols)
        driver, wake_timeout_s, call_cap, token_cap = self._driver_settings(req)
        allowed, sup_limits = await self._supervision(req, kind, symbols)
        self._check_caps()
        step = TIMEFRAME_MS[timeframe]
        now = self._clock()
        last = closed_time(now, step)
        prices: dict[str, Decimal] = {}
        for symbol in symbols:
            candles = await self._source.fetch_candles(symbol, timeframe, last, last + step)
            if not candles:
                raise DomainError(
                    ErrorInfo(
                        code="no_market_data",
                        message=f"No closed {timeframe} candle for {symbol} yet.",
                        hint="retry in a few seconds",
                        location="symbols",
                    )
                )
            prices[symbol] = Decimal(str(candles[-1].c))
        _check_levels(req, prices)
        agent_id = new_agent_id(uuid.uuid4().hex)
        config = AgentConfig(
            agent_id=agent_id,
            created=now,
            symbols=symbols,
            quote_asset=quote_asset,
            timeframe=timeframe,
            budget=budget,
            start_value=budget,
            instructions=instructions,
            limits=limits,
            take_profit_pct=None if setup else req.take_profit_pct,
            stop_below={s.upper(): v for s, v in req.stop_below.items()},
            stop_above={s.upper(): v for s, v in req.stop_above.items()},
            silent_pause=req.silent_pause,
            driver=driver,
            wake_timeout_s=wake_timeout_s,
            call_cap=call_cap,
            token_cap=token_cap,
            kind=kind,
            allowed=allowed,
            supervisor=sup_limits,
            rebalance=None if setup is None else _rebalance_json(setup, prices),
            market=market,
        )
        starting = _initial_state(now, last, budget, prices)
        self._store.create(config, AgentChange(agent_id, starting, [], [], [], [], []))
        key = agent_key(agent_id)
        amounts = {quote_asset: budget}
        reserved: list[Wallet] = []
        runs: list[AgentRun] = []
        futures = self._futures_port() if market == MARKET_FUTURES else None

        def mutate() -> None:
            if futures is None:
                reserved.append(self._paper.wallets.reserve(key, amounts))
                self._paper.note_ledger(_ledger(self._clock(), key, amounts, "reserve"))

        def running() -> AgentChange:
            wallet = reserved[0] if reserved else Wallet()
            run = AgentRun(self._env(), AgentRecord(config, starting), wallet, futures)
            runs.append(run)
            return run.start_change(self._clock())

        try:
            if futures is not None:
                futures.fund(key, budget)
            self._unit("reserve", mutate, running)
        except Exception:
            if futures is None:
                self._paper.wallets.drop(key)
            else:
                self._release_futures_quietly(key)
            self._settle_start(config, "start_failed")
            raise
        run = runs[0]
        run.mark_started(run.state)
        run.attach()
        self._runs[agent_id] = run
        await self._watch(run)
        return await self.view(agent_id)

    async def stop(self, agent_id: str, close: bool) -> StopResult:
        await self._ready()
        run = self._runs.get(agent_id)
        if run is not None:
            await run.stop(close=close, reason="stopped by request")
        view = await self.view(agent_id)
        return StopResult(view, self._released.pop(agent_id, {}))

    async def close_futures(self, agent_id: str) -> StopResult:
        """The person's close of a stopped futures session's leftover positions (F25): its open
        orders are cancelled, each leg is closed at market (reduce-only), and the free quote goes
        back to the futures wallet. Only the person may call it; the LLM has no such tool."""
        await self._ready()
        record = self._store.load(agent_id)
        if record is None:
            raise _not_found(agent_id)
        if record.config.market != MARKET_FUTURES:
            raise shape_error("market", "only a futures session holds futures positions")
        if record.state.status not in (Status.STOPPED, Status.FAILED):
            raise shape_error("status", "stop the session before closing its futures positions")
        key = agent_key(agent_id)
        futures = self._futures_port()
        account = futures.account(key)
        for order in account.open_orders():
            await futures.cancel(key, order.order_id)
        one_way = account.position_mode is PositionMode.ONE_WAY
        for position in account.positions():
            req = closing_request(position, one_way, OrderSource.MANUAL, agent_id)
            await futures.place(key, req)
        return StopResult(await self.view(agent_id), self._release_futures(key))

    async def pause(self, agent_id: str, by: str) -> AgentView:
        run = self._live_run(agent_id)
        reason = PauseReason.PERSON if by == PERSON else PauseReason.LLM
        await run.pause(reason, self._clock(), f"paused by {by}")
        return await self.view(agent_id)

    async def resume(self, agent_id: str, by: str) -> AgentView:
        run = self._live_run(agent_id)
        await run.resume(by, self._clock())
        return await self.view(agent_id)

    async def tighten(self, agent_id: str, changes: Mapping[str, object]) -> AgentView:
        """The LLM's change: only stricter limits are accepted."""
        return await self._change_limits(agent_id, changes, LLM)

    async def loosen(self, agent_id: str, changes: Mapping[str, object]) -> AgentView:
        """The person's change: any valid limit."""
        return await self._change_limits(agent_id, changes, PERSON)

    async def _change_limits(
        self, agent_id: str, changes: Mapping[str, object], by: str
    ) -> AgentView:
        run = self._live_run(agent_id)
        current = run.limits
        updated = tighten(current, changes) if by == LLM else loosen(current, changes)
        names = ", ".join(sorted(changes)) or "none"
        await run.set_limits(updated, by, self._clock(), f"changed {names}")
        return await self.view(agent_id)

    async def _supervision(
        self, req: StartRequest, kind: str, symbols: tuple[str, ...]
    ) -> tuple[tuple[Allowed, ...], SupervisorLimits]:
        """The allowed strategies (qualified now) and the child limits of a supervisor. A trade
        session takes none of them."""
        if kind != KIND_SUPERVISE:
            if req.allowed or any(
                v is not None for v in (req.min_run_hours, req.max_starts_per_day, req.max_children)
            ):
                raise shape_error("kind", "strategies and child limits need kind=supervise")
            return (), SupervisorLimits()
        if self._supervisor is None:
            raise shape_error("kind", "supervisor sessions are not available in this build")
        check_allowed_list(req.allowed)
        limits = supervisor_limits(req.min_run_hours, req.max_starts_per_day, req.max_children)
        allowed = await self._supervisor.qualify(req.allowed, symbols)
        return allowed, limits

    async def children(self, agent_id: str) -> list[RunView]:
        if self._store.load(agent_id) is None:
            raise _not_found(agent_id)
        return [] if self._live is None else await self._live.children(agent_id)

    async def set_allowed(self, agent_id: str, entries: Sequence[AllowRequest]) -> AgentView:
        """The person's change of a supervisor's strategies: each is qualified again, and the
        change is journaled like a loosened limit."""
        await self._ready()
        run = self._live_run(agent_id)
        if run.config.kind != KIND_SUPERVISE or self._supervisor is None:
            raise shape_error("kind", "only a supervisor session has allowed strategies")
        check_allowed_list(entries)
        allowed = await self._supervisor.qualify(entries, run.config.symbols)
        names = ", ".join(entry.ref() for entry in allowed)
        await run.set_allowed(allowed, PERSON, self._clock(), names)
        return await self.view(agent_id)

    def min_quote(self, symbol: str) -> Decimal:
        """The symbol's minimum order value (0 when the exchange sets none)."""
        info = self._paper.symbols.get(symbol)
        return info.notional.min_notional if info is not None and info.notional else Decimal(0)

    def free_quote(self, agent_id: str) -> Decimal:
        """The free quote of the session's sub-wallet: what its children may be funded from."""
        run = self._live_run(agent_id)
        return run.wallet.balance(run.config.quote_asset).free

    async def refuse(self, agent_id: str, refusal: Refusal) -> None:
        """Journal a refused supervisor action (see AgentRun._refuse)."""
        run = self._live_run(agent_id)
        await run.refuse(refusal, self._clock())

    def kind_of(self, agent_id: str) -> str:
        run = self._runs.get(agent_id)
        if run is not None:
            return run.config.kind
        record = self._store.load(agent_id)
        if record is None:
            raise _not_found(agent_id)
        return record.config.kind

    def child_changed(self, agent_id: str, kind: str, detail: str) -> None:
        """Called by the live runs (ParentPort): a child of this session started or stopped."""
        run = self._runs.get(agent_id)
        if run is None:
            raise _not_live(agent_id, "not running")
        run.child_changed(kind, detail)

    def reload(self, agent_id: str) -> None:
        run = self._runs.get(agent_id)
        if run is not None:
            run.reload_after_failed_save()

    def _children_value(self, agent_id: str, prices: Mapping[str, Decimal]) -> Decimal | None:
        return _ZERO if self._live is None else self._live.children_value(agent_id, prices)

    async def _stop_children(self, agent_id: str, close: bool) -> None:
        if self._live is not None:
            await self._live.stop_children(agent_id, close)

    def _driver_settings(self, req: StartRequest) -> tuple[str, int, int, int]:
        """The driver and its limits. The LLM may lower the caps and never raise them."""
        driver = req.driver or (
            DRIVER_BUILTIN
            if self._driver is not None and self._driver.usable()
            else DRIVER_EXTERNAL
        )
        if driver not in DRIVERS:
            raise shape_error("driver", f"driver must be one of {', '.join(DRIVERS)}")
        if driver != DRIVER_BUILTIN:
            return driver, DEFAULT_WAKE_TIMEOUT_S, DEFAULT_CALL_CAP, DEFAULT_TOKEN_CAP
        if self._driver is None:
            raise shape_error("driver", "built-in agents are not available in this build")
        self._driver.require()
        timeout = DEFAULT_WAKE_TIMEOUT_S if req.wake_timeout_s is None else req.wake_timeout_s
        if not MIN_WAKE_TIMEOUT_S <= timeout <= MAX_WAKE_TIMEOUT_S:
            raise shape_error(
                "wake_timeout_s",
                f"wake_timeout_s must be from {MIN_WAKE_TIMEOUT_S} to {MAX_WAKE_TIMEOUT_S}",
            )
        calls = _cap_value("call_cap", req.call_cap, DEFAULT_CALL_CAP, req.by)
        tokens = _cap_value("token_cap", req.token_cap, DEFAULT_TOKEN_CAP, req.by)
        return driver, timeout, calls, tokens

    def _live_run(self, agent_id: str) -> AgentRun:
        run = self._runs.get(agent_id)
        if run is None:
            record = self._store.load(agent_id)
            if record is None:
                raise _not_found(agent_id)
            raise _not_live(agent_id, record.state.status)
        return run

    # Orders

    async def place(self, agent_id: str, req: OrderRequest) -> list[Order]:
        await self._ready()
        run = self._live_run(agent_id)
        return [await run.place(req, self._clock())]

    async def place_oco(
        self, agent_id: str, above: OrderRequest, below: OrderRequest
    ) -> tuple[Order, Order]:
        await self._ready()
        run = self._live_run(agent_id)
        return await run.place_oco(above, below, self._clock())

    async def place_list(
        self, agent_id: str, working: OrderRequest, pending: Sequence[OrderRequest]
    ) -> tuple[Order, ...]:
        await self._ready()
        run = self._live_run(agent_id)
        return await run.place_list(working, pending, self._clock())

    async def cancel(self, agent_id: str, order_id: int) -> tuple[Order, dict[str, Decimal]]:
        """Cancel one order. Returns it with the funds it released to the session's wallet."""
        await self._ready()
        run = self._live_run(agent_id)
        before = run.account.locked_by_asset()
        order = await run.cancel(order_id)
        after = run.account.locked_by_asset()
        released = {
            a: v - after.get(a, _ZERO) for a, v in before.items() if v > after.get(a, _ZERO)
        }
        return order, released

    async def orders(
        self, agent_id: str, status: str, symbol: str | None, limit: int, offset: int
    ) -> list[Order]:
        if self._is_futures(agent_id):
            account = self._futures_port().account(agent_key(agent_id))
            orders = [*account.history(), *account.open_orders()]
        else:
            orders = self._account_of(agent_id).orders
        picked = [o for o in orders if (o.status in _OPEN) == (status == "open")]
        picked = [o for o in picked if symbol is None or o.symbol == symbol]
        picked.sort(key=lambda o: o.order_id, reverse=True)
        return picked[offset : offset + limit]

    async def fills(self, agent_id: str, symbol: str | None, limit: int, offset: int) -> list[Fill]:
        if self._is_futures(agent_id):
            source = self._futures_port().account(agent_key(agent_id)).fills()
        else:
            source = self._account_of(agent_id).fills
        found = [f for f in source if symbol is None or f.symbol == symbol]
        found.sort(key=lambda f: f.trade_id, reverse=True)
        return found[offset : offset + limit]

    def _account_of(self, agent_id: str) -> AccountState:
        run = self._runs.get(agent_id)
        if run is not None:
            return run.account.state()
        record = self._store.load(agent_id)
        if record is None:
            raise _not_found(agent_id)
        return record.state.account

    # Journal

    async def log_decision(self, agent_id: str, data: DecisionInput) -> DecisionRecord:
        await self._ready()
        run = self._runs.get(agent_id)
        if run is None:
            record = self._store.load(agent_id)
            if record is None:
                raise _not_found(agent_id)
            raise _not_live(agent_id, record.state.status)
        return await run.decide(data, self._clock())

    def decision_input(
        self,
        action: str,
        reasoning: str,
        confidence: str | None,
        next_check: str | None,
        model: str | None,
        tokens_in: int | None,
        tokens_out: int | None,
        kind: str = KIND_TRADE,
    ) -> DecisionInput:
        return check_decision(
            action, reasoning, confidence, next_check, model, tokens_in, tokens_out, kind
        )

    async def decisions(self, agent_id: str, limit: int, offset: int) -> list[DecisionRecord]:
        if self._store.load(agent_id) is None:
            raise _not_found(agent_id)
        return self._store.decisions(agent_id, limit, offset)

    async def journal(self, agent_id: str) -> list[DecisionRecord]:
        """Every decision of the session, oldest first (for counts over the whole session)."""
        if self._store.load(agent_id) is None:
            raise _not_found(agent_id)
        return self._store.all_decisions(agent_id)

    def symbol_rules(self) -> tuple[Mapping[str, SymbolInfo], Mapping[str, FeeSchedule]]:
        """The symbol rules and fees the sessions trade under (the same as the live orders)."""
        return self._paper.symbols, self._paper.fees

    async def note_briefing(self, agent_id: str, text: str) -> str:
        """Keep the briefing the driver read, for the next decision's journal entry."""
        run = self._live_run(agent_id)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        await run.brief(text, digest, self._clock())
        return digest

    # Reading

    async def view(self, agent_id: str) -> AgentView:
        await self._ready()
        record = self._store.load(agent_id)
        if record is None:
            raise _not_found(agent_id)
        run = self._runs.get(agent_id)
        now = self._clock()
        config = record.config
        if config.market == MARKET_FUTURES:
            return self._futures_view(record, run, now)
        wallet = _balances(record, run)
        prices = _prices(record, run, self._paper)
        equity = _equity(config, wallet, prices)
        if equity is not None and config.kind == KIND_SUPERVISE:
            children = self._children_value(agent_id, prices)
            equity = None if children is None else equity + children
        orders_left = max(
            0,
            config.limits.orders_per_hour
            - sum(1 for o in record.state.account.orders if o.time > now - _HOUR_MS),
        )
        loss_left = None if equity is None else equity - _floor(config, record)
        positions = _positions(record, wallet, prices, self._paper)
        return AgentView(
            record=record,
            equity=equity,
            positions=tuple(positions),
            orders_left=orders_left,
            loss_left=loss_left,
            position_used_pct=_used_pct(config, positions),
            decisions=tuple(self._store.decisions(agent_id, 5, 0)),
        )

    def _futures_view(self, record: AgentRecord, run: AgentRun | None, now: int) -> AgentView:
        """The view of a futures session: its equity, legs and orders from its futures account."""
        config = record.config
        equity = None if run is None else run.equity()
        legs: list[PositionView] = []
        if run is not None:
            legs = self._futures_port().position_views(run.key)
        used = sum((leg.margin for leg in legs), _ZERO)
        used_pct = used / config.budget * HUNDRED if config.budget > 0 else _ZERO
        orders_used = 0 if run is None else run.orders_last_hour(now)
        loss_left = None if equity is None else equity - _floor(config, record)
        return AgentView(
            record=record,
            equity=equity,
            positions=(),
            orders_left=max(0, config.limits.orders_per_hour - orders_used),
            loss_left=loss_left,
            position_used_pct=used_pct,
            decisions=tuple(self._store.decisions(config.agent_id, 5, 0)),
            futures=tuple(legs),
        )

    async def equity_points(self, agent_id: str) -> list[EquityPoint]:
        if self._store.load(agent_id) is None:
            raise _not_found(agent_id)
        return self._store.equity(agent_id)

    async def events(self, agent_id: str) -> list[AccountEventRow]:
        if self._store.load(agent_id) is None:
            raise _not_found(agent_id)
        return self._store.events(agent_id)

    async def sessions(self, limit: int) -> list[AgentView]:
        return [await self.view(r.config.agent_id) for r in self._store.recent(limit)]

    async def facts(self, agent_id: str) -> SessionFacts:
        """What the session briefing shows: the same numbers as `view`."""
        view = await self.view(agent_id)
        record = view.record
        state = record.state
        since = state.prev_wake or 0
        supervisor: tuple[str, ...] = ()
        if record.config.kind == KIND_SUPERVISE and self._live is not None:
            children = await self._live.children(agent_id)
            starts = self._live.starts_since(agent_id, self._clock() - DAY_MS)
            supervisor = _supervisor_lines(record, children, starts, self._clock())
        lines = [
            f"{_clock(e.time)} {e.kind} {e.detail}"
            for e in self._store.events(record.config.agent_id)
            if e.time > since
        ]
        lines += [
            f"{_clock(f.time)} fill {f.side} {fmt_decimal(f.qty)} {f.symbol} "
            f"@ {fmt_decimal(f.price)}"
            for f in record.state.account.fills
            if f.time > since
        ]
        return SessionFacts(
            agent_id=record.config.agent_id,
            wake=state.wakes,
            status=state.status,
            as_of=_clock(self._clock()),
            timeframe=record.config.timeframe,
            symbols=record.config.symbols,
            cash=self._cash_of(record),
            equity=view.equity if view.equity is not None else _ZERO,
            start_equity=record.config.start_value,
            positions=_position_lines(view),
            orders_left=view.orders_left,
            orders_per_hour=record.config.limits.orders_per_hour,
            loss_left=_ZERO if view.loss_left is None else view.loss_left,
            position_used_pct=view.position_used_pct,
            max_position_pct=record.config.limits.max_position_pct,
            since_wake=tuple(lines[-_SINCE_LINES:]),
            decisions=tuple(DecisionLine(d.time, d.action, d.reasoning) for d in view.decisions),
            pause_reason=state.pause_reason,
            supervisor_lines=supervisor,
        )

    def _cash_of(self, record: AgentRecord) -> Decimal:
        if record.config.market != MARKET_FUTURES:
            return _cash(record, self._balances_of(record))
        if self._runs.get(record.config.agent_id) is None:
            return _ZERO
        account = self._futures_port().account(agent_key(record.config.agent_id))
        return account.wallet.balance(record.config.quote_asset).total

    def _balances_of(self, record: AgentRecord) -> dict[str, tuple[Decimal, Decimal]]:
        run = self._runs.get(record.config.agent_id)
        return _balances(record, run)

    # Recovery

    async def recover(self) -> list[str]:
        """Settle what a restart left: a start that did not finish is failed and its funds go
        back; a session that stopped with funds still held gets them back. Live sessions are
        reattached. Missed wake-ups are not replayed (the first poll reports a gap)."""
        await self._ready()
        recovered: list[str] = []
        for record in self._store.starting():
            self._settle_start(record.config, "interrupted_start")
        for record in self._store.finished_with_funds():
            held = self._held(agent_key(record.config.agent_id))
            if held:
                self._release_orphan(record, held)
        for record in self._store.live():
            agent_id = record.config.agent_id
            if record.config.market == MARKET_FUTURES:
                await self._reattach_futures(record)
                recovered.append(agent_id)
                continue
            if not self._held(agent_key(agent_id)):
                self._end_recovered(record)
                continue
            wallet = _wallet_of(record.state)
            self._paper.wallets.adopt(agent_key(agent_id), wallet)
            run = AgentRun(self._env(), record, wallet)
            run.attach()
            self._runs[agent_id] = run
            await self._watch(run)
            await run.interrupted(self._clock())
            recovered.append(agent_id)
        for agent_id in recovered:
            run = self._runs[agent_id]
            if run.wake_ready():
                self._wakeup(agent_id)
        return recovered

    async def _reattach_futures(self, record: AgentRecord) -> None:
        """A futures session keeps its funds in its futures account, which the futures service
        has replayed from its journal: the session only reattaches to it."""
        run = AgentRun(self._env(), record, Wallet(), self._futures_port())
        run.attach()
        self._runs[record.config.agent_id] = run
        await self._watch(run)
        await run.interrupted(self._clock())

    def _release_futures(self, key: str) -> dict[str, Decimal]:
        """Give a futures session's free quote back to the futures wallet. Nothing moves while it
        holds positions or open orders: their margin stays with the session."""
        futures = self._futures_port()
        account = futures.account(key)
        if account.positions() or account.open_orders():
            return {}
        amount = futures.release(key)
        return {account.quote_asset: amount} if amount > _ZERO else {}

    def _release_futures_quietly(self, key: str) -> None:
        with contextlib.suppress(DomainError):
            self._release_futures(key)

    def _held(self, key: str) -> dict[str, Decimal]:
        net: dict[str, Decimal] = {}
        for row in self._paper.ledger(key, _ALL_ROWS, 0):
            net[row.asset] = net.get(row.asset, _ZERO) + row.free_delta + row.locked_delta
        return {a: v for a, v in net.items() if v > _ZERO}

    def _settle_start(self, config: AgentConfig, reason: str) -> None:
        record = self._store.load(config.agent_id)
        if record is None:
            return
        now = self._clock()
        key = agent_key(config.agent_id)
        if config.market == MARKET_FUTURES:
            self._release_futures_quietly(key)
        held = self._held(key)
        state = replace(record.state, status=Status.FAILED, ended=now, stop_reason=reason)
        detail = f"start failed ({reason}); returned to spot: {_amounts(held) or 'nothing'}"
        event = AccountEventRow(now, "failed", detail)
        failed = draft(EventKind.AGENT_STOPPED, now, key, f"start failed ({reason})")
        change = AgentChange(config.agent_id, state, [], [], [], [event], [], [failed])
        self._settle(key, held, "orphan reservation from an interrupted start", change)

    def _release_orphan(self, record: AgentRecord, held: dict[str, Decimal]) -> None:
        now = self._clock()
        event = AccountEventRow(now, "released", f"orphan reservation: {_amounts(held)} to spot")
        change = AgentChange(record.config.agent_id, record.state, [], [], [], [event], [])
        self._settle(
            agent_key(record.config.agent_id),
            held,
            "orphan reservation from an interrupted stop",
            change,
        )

    def _end_recovered(self, record: AgentRecord) -> None:
        now = self._clock()
        state = replace(record.state, status=Status.STOPPED, ended=now, stop_reason="recovered")
        event = AccountEventRow(now, "stopped", "recovered: no reservation was held at restart")
        change = AgentChange(record.config.agent_id, state, [], [], [], [event], [])
        self._store.commit(change)

    # Plumbing

    async def _ready(self) -> None:
        await self._paper.ensure_started()
        if not self._hooked:
            self._paper.live.add_on_trade(self._on_trade)
            self._hooked = True

    def _quote_asset(self, symbols: tuple[str, ...]) -> str:
        quotes: set[str] = set()
        for symbol in symbols:
            info = self._paper.symbols.get(symbol)
            if info is None:
                raise unknown_symbol_error(symbol)
            quotes.add(info.quote_asset)
        if len(quotes) > 1:
            raise shape_error(
                "symbols", "all symbols of a session must trade against one quote asset"
            )
        return quotes.pop()

    def _env(self) -> AgentEnv:
        return AgentEnv(
            store=self._store,
            live=self._paper.live,
            clock=self._clock,
            info=self._paper.symbols,
            fees=self._paper.fees,
            finish=self._finish,
            hold=self._paper.hold,
            on_finish=self._finished,
            wakeup=self._wakeup,
            children_value=self._children_value,
            stop_children=self._stop_children,
        )

    async def _watch(self, run: AgentRun) -> None:
        config = run.config
        self._feeds[config.agent_id] = []
        for symbol in config.symbols:
            await self._paper.live.watch(symbol)
            feed = _SymbolFeed(run, symbol)
            self._poller(symbol, config.timeframe).add(feed)
            self._feeds[config.agent_id].append(feed)

    def _poller(self, symbol: str, timeframe: str) -> CandlePoller:
        key = (symbol, timeframe)
        poller = self._pollers.get(key)
        if poller is None:
            poller = CandlePoller(symbol, timeframe, self._source, self._clock, self._sleep)
            self._pollers[key] = poller
            self._start_task(key, poller)
        return poller

    def _start_task(self, key: tuple[str, str], poller: CandlePoller) -> None:
        if not self._background or key in self._poll_tasks:
            return
        self._poll_tasks[key] = asyncio.get_running_loop().create_task(poller.run())

    def _finished(self, run: AgentRun) -> None:
        self._runs.pop(run.agent_id, None)
        for feed in self._feeds.pop(run.agent_id, []):
            poller = self._pollers.get((feed.symbol, run.config.timeframe))
            if poller is not None:
                poller.remove(feed)

    def on_price_alert(self, symbol: str, now: int) -> None:
        """Called by the alert service when a price alert fires. Sessions on the symbol wake."""
        for run in list(self._runs.values()):
            if run.queue_wake(symbol, now):
                task = asyncio.get_running_loop().create_task(run.run_pending())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    def _on_trade(self, trade: PublicTrade) -> None:
        for run in list(self._runs.values()):
            if run.queue_trade_action(trade.symbol, trade.price, trade.time):
                task = asyncio.get_running_loop().create_task(run.run_pending())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    def _unit(
        self, kind: str, mutate: Callable[[], None], change: Callable[[], AgentChange]
    ) -> None:
        """Apply a wallet change and save the session's row in one transaction. On failure
        nothing is saved and the paper book reloads from disk."""
        try:
            with self._store.unit():
                self._paper.write(kind, mutate, also=lambda: self._store.commit(change()))
        except Exception:
            self._paper.reload()
            raise

    def _finish(self, agent_id: str, change: AgentChange) -> dict[str, Decimal]:
        key = agent_key(agent_id)
        if self._is_futures(agent_id):
            moved = self._release_futures(key)
            self._unit("release", lambda: None, lambda: change)
            self._released[agent_id] = moved
            return moved
        held = self._paper.wallets.release_plan(key)
        moved = dict(held)

        def go() -> None:
            for asset, amount in held.items():
                self._paper.wallets.top_up(asset, amount)
            self._paper.note_ledger(_ledger(self._clock(), key, held, "release"))

        self._unit("release", go, lambda: change)
        self._paper.wallets.drop(key)
        self._released[agent_id] = moved
        return moved

    def _settle(self, key: str, held: dict[str, Decimal], note: str, change: AgentChange) -> None:
        if not held:
            self._store.commit(change)
            return
        now = self._clock()
        rows = [LedgerRow(now, key, "release", a, -v, _ZERO, note=note) for a, v in held.items()]

        def go() -> None:
            for asset, amount in held.items():
                self._paper.wallets.top_up(asset, amount)
            self._paper.note_ledger(rows)

        self._unit("release", go, lambda: change)

    def add_poll_hook(self, hook: Callable[[], Awaitable[None]]) -> None:
        """Run after every poll of the sessions' candles (F34 fills outcomes this way)."""
        self._poll_hooks.append(hook)

    def set_poll_background(self) -> None:
        self._background = True
        for key, poller in self._pollers.items():
            self._start_task(key, poller)

    async def poll_all(self) -> None:
        for poller in list(self._pollers.values()):
            await poller.poll()
        await self._supervisor_prices()
        for hook in self._poll_hooks:
            await hook()

    async def _supervisor_prices(self) -> None:
        """A supervisor's loss limits follow the market every minute, not only at its 4 h wake
        candles: each closed one-minute candle of its symbols updates its prices and samples its
        equity. Wake-ups stay on the 4 h candle closes."""
        now = self._clock()
        step = TIMEFRAME_MS["1m"]
        for agent_id, run in list(self._runs.items()):
            if not run.live or run.config.kind != KIND_SUPERVISE:
                continue
            for symbol in run.config.symbols:
                found = await self._source.fetch_candles(symbol, "1m", now - 2 * step, now)
                closed = [c for c in found if c.t + step <= now]
                if not closed:
                    continue
                newest = max(closed, key=lambda c: c.t)
                key = (agent_id, symbol)
                if newest.t <= self._price_seen.get(key, -1):
                    continue
                self._price_seen[key] = newest.t
                await run.on_price_candle(symbol, newest, now)

    async def close(self) -> None:
        pending: list[asyncio.Task[object]] = [*self._poll_tasks.values(), *self._tasks]
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._poll_tasks = {}


def _position_lines(view: AgentView) -> tuple[PositionLine, ...]:
    if view.futures:
        return tuple(
            PositionLine(
                leg.symbol,
                leg.size,
                leg.entry,
                leg.unrealised,
                side="LONG" if leg.size > _ZERO else "SHORT",
                mark=leg.mark,
                liquidation=leg.liquidation_price,
                margin_ratio=leg.margin_ratio,
            )
            for leg in view.futures
        )
    return tuple(
        PositionLine(p.symbol, p.quantity, p.avg_entry, p.unrealised) for p in view.positions
    )


def _cap_value(name: str, value: int | None, default: int, by: str) -> int:
    if value is None:
        return default
    if value < 1:
        raise shape_error(name, f"{name} must be at least 1")
    return min(value, default) if by == LLM else value


def _rebalance_json(setup: Setup, start_prices: Mapping[str, Decimal]) -> dict[str, Any]:
    """The setup as stored, with the prices at start: the buy and hold benchmark needs them."""
    return {
        **setup_to_json(setup),
        "start_prices": {s: str(p) for s, p in start_prices.items()},
    }


def _rebalance_limits(base: Limits) -> Limits:
    """The hard limits of a rebalance session: the same caps, sized for a portfolio. One order
    may be the whole budget (the initial allocation buys every coin at once), a rebalance sends
    up to two orders per coin at each wake, and IOC orders rest nowhere, so no minimum gap."""
    return replace(
        base,
        max_position_pct=HUNDRED,
        max_order_pct=HUNDRED,
        orders_per_hour=REBALANCE_ORDERS_PER_HOUR,
        min_gap_s=0,
        max_open_orders=REBALANCE_MAX_SYMBOLS * 2,
    )


def _rebalance_setup(req: StartRequest) -> Setup | None:
    """The validated rebalance setup of a bot.rebalance session; None for other drivers."""
    if req.driver != DRIVER_REBALANCE:
        return None
    if req.rebalance is None:
        raise shape_error("rebalance", "a bot.rebalance session needs its rebalance settings")
    return setup_from_params(validate_bot_params(REBALANCE, req.rebalance))


def _limits_for(req: StartRequest) -> Limits:
    changes = dict(req.limits or {})
    if req.by == LLM:
        return tighten(DEFAULT_LIMITS, changes)
    return loosen(DEFAULT_LIMITS, changes)


def _initial_state(
    now: int, last: int, budget: Decimal, prices: Mapping[str, Decimal]
) -> AgentState:
    return AgentState(
        status=Status.STARTING,
        pause_reason=None,
        stop_reason=None,
        ended=None,
        last_candle=last,
        wakes=0,
        pending=None,
        unanswered=0,
        wake_time=None,
        prev_wake=None,
        day_start=utc_day_start(now),
        day_equity=budget,
        resume_at=None,
        open_refusals=(),
        recent_refusals=(),
        cancelled=(),
        decision_mark=1,
        briefing=None,
        prices=dict(prices),
        wallet={},
        account=_empty_account(),
        matcher=MatcherState(frozenset(), {}, {}),
    )


def _supervisor_lines(
    record: AgentRecord, children: Sequence[RunView], starts: int, now: int
) -> tuple[str, ...]:
    """The supervisor part of the session briefing: the allowed strategies with their backtest,
    and each child with its age, when it can be stopped, its P&L and its drawdown."""
    config = record.config
    limits = config.supervisor
    lines = ["Allowed strategies:"]
    for entry in config.allowed:
        ranges = ", ".join(f"{k} {r.describe()}" for k, r in entry.ranges.items())
        s = entry.summary
        lines.append(
            f"  {entry.ref()} ranges {ranges or 'saved defaults'}; backtest "
            f"{s.get('return_pct', '-')}% return, max drawdown {s.get('max_drawdown_pct', '-')}%, "
            f"sharpe {s.get('sharpe', '-')}, {s.get('round_trips', '-')} trades, "
            f"{s.get('period', '-')}"
        )
    lines.append(
        f"Child runs: {sum(c.record.state.ended is None for c in children)} running of at most "
        f"{limits.max_children}; starts in the "
        f"last 24 h {starts} of {limits.max_starts_per_day}; min run {limits.min_run_hours} h"
    )
    # Only running children are listed as running. AC8 run 4: stopped children were listed too,
    # so the model "stopped" the same child again at later wakes.
    stopped = [c for c in children if c.record.state.ended is not None]
    children = [c for c in children if c.record.state.ended is None]
    if not children:
        lines.append("  none")
    min_run = limits.min_run_hours * _HOUR_MS
    for view in children:
        child = view.record.config
        perf = view.performance
        age = (now - child.created) / _HOUR_MS
        drawdown = "n/a" if perf.max_drawdown_pct is None else f"{perf.max_drawdown_pct:.2f}%"
        pnl = "n/a" if perf.return_pct is None else f"{perf.return_pct:.2f}%"
        # A bare clock time reads as today: after midnight a model took "after 08:00" (yesterday)
        # as still ahead. Say "now", or how long is left.
        left = (child.created + min_run - now) / _HOUR_MS
        stop = "can stop now" if left <= 0 else f"can stop in {left:.1f} h"
        lines.append(
            f"  {child.run_id} {child.label} params {dict(child.params) or 'defaults'} "
            f"age {age:.1f} h, {stop}, "
            f"P&L {pnl}, drawdown {drawdown}, "
            f"fills {perf.fills}"
        )
    if stopped:
        lines.append(f"Stopped children (no action needed): {len(stopped)}")
        for view in stopped[-3:]:
            child = view.record.config
            pnl = view.performance.return_pct
            lines.append(
                f"  {child.run_id} {child.label} stopped {_clock(view.record.state.ended or now)} "
                f"({view.record.state.stop_reason or 'stopped'}), "
                f"P&L {'n/a' if pnl is None else f'{pnl:.2f}%'}"
            )
    return tuple(lines)


def _amounts(amounts: Mapping[str, Decimal]) -> str:
    return ", ".join(f"{fmt_decimal(v)} {a}" for a, v in sorted(amounts.items()))


def _clock(ms: int) -> str:
    seconds = ms // 1000
    hours, rest = divmod(seconds % 86_400, 3600)
    minutes = rest // 60
    return f"{hours:02d}:{minutes:02d} UTC"


def _balances(record: AgentRecord, run: AgentRun | None) -> dict[str, tuple[Decimal, Decimal]]:
    if run is None:
        return dict(record.state.wallet)
    return {b.asset: (b.free, b.locked) for b in run.wallet.balances()}


def _prices(record: AgentRecord, run: AgentRun | None, paper: PaperBook) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for symbol in record.config.symbols:
        price = paper.live.last_price(symbol) if run is not None else None
        stored = record.state.prices.get(symbol)
        chosen = price if price is not None else stored
        if chosen is not None:
            out[symbol] = chosen
    return out


def _equity(
    config: AgentConfig,
    wallet: Mapping[str, tuple[Decimal, Decimal]],
    prices: Mapping[str, Decimal],
) -> Decimal | None:
    quote = wallet.get(config.quote_asset, (_ZERO, _ZERO))
    total = quote[0] + quote[1]
    for symbol in config.symbols:
        base = _base_of(config, symbol)
        held = wallet.get(base, (_ZERO, _ZERO))
        price = prices.get(symbol)
        if price is None:
            if held[0] + held[1] > 0:
                return None
            continue
        total += (held[0] + held[1]) * price
    return total


def _base_of(config: AgentConfig, symbol: str) -> str:
    return symbol[: -len(config.quote_asset)] if symbol.endswith(config.quote_asset) else symbol


def _cash(record: AgentRecord, wallet: Mapping[str, tuple[Decimal, Decimal]]) -> Decimal:
    free, locked = wallet.get(record.config.quote_asset, (_ZERO, _ZERO))
    return free + locked


def _floor(config: AgentConfig, record: AgentRecord) -> Decimal:
    return record.state.day_equity * (1 - config.limits.daily_loss_pct / Decimal(100))


def _positions(
    record: AgentRecord,
    wallet: Mapping[str, tuple[Decimal, Decimal]],
    prices: Mapping[str, Decimal],
    paper: PaperBook,
) -> list[Position]:
    config = record.config
    states = build_positions(record.state.account.fills, paper.symbols)
    out: list[Position] = []
    for symbol in config.symbols:
        base = paper.symbols[symbol].base_asset
        held = wallet.get(base, (_ZERO, _ZERO))
        quantity = held[0] + held[1]
        state = states.get(base)
        avg = state.avg_cost if state is not None and state.avg_cost > _ZERO else None
        last = prices.get(symbol)
        value = None if last is None else quantity * last
        unrealised = None if avg is None or last is None else (last - avg) * quantity
        out.append(Position(symbol, quantity, avg, last, value, unrealised))
    return out


def _used_pct(config: AgentConfig, positions: Sequence[Position]) -> Decimal:
    if config.budget <= 0:
        return _ZERO
    worst = max((p.value or _ZERO for p in positions), default=_ZERO)
    return worst / config.budget * Decimal(100)
