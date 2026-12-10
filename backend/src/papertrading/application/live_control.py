"""Live runs (U10, U11, U12): start, list, get and stop; the run limit; recovery at start-up.

A run reserves its funds from the spot wallet when it starts, trades only from its own
sub-wallet, and returns what is left when it stops. Its candles come from a candle poller per
symbol and timeframe.
"""

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Protocol

from papertrading.application.candle_poller import CandlePoller, closed_time
from papertrading.application.futures_matching import FuturesLive, FuturesMatching
from papertrading.application.futures_requests import check_market
from papertrading.application.futures_requests import service as futures_service
from papertrading.application.live_runner import (
    LiveRun,
    RunEnv,
    WalletSnapshot,
    _wallet_of,
    open_session,
)
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import (
    TIMEFRAME_MS,
    AccountEventRow,
    ClosedCandleSource,
    LedgerRow,
    LiveChange,
    LiveRunConfig,
    LiveRunRecord,
    LiveRunState,
    LiveRunStore,
    SandboxPort,
)
from papertrading.application.strategies import StrategyService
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
from papertrading.domain.exchange.positions import realized_by_quote
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.live.events import EventKind, draft
from papertrading.domain.live.performance import Performance, performance
from papertrading.domain.live.risk import RiskStops, equity_hit, price_hit, validate_stops
from papertrading.domain.market.stocks import refuse_live
from papertrading.domain.models import Fill, Order, OrderStatus

_DAY_MS = 86_400_000
_DAYS_PER_YEAR = 365
_OPEN = (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)
_MAX_LIMIT = 50


MARKET_FUTURES = "futures"


@dataclass(frozen=True, slots=True)
class StartRequest:
    symbol: str
    timeframe: str
    quote: Decimal
    strategy: str | None = None
    code: str | None = None
    base: Decimal | None = None
    params: dict[str, object] | None = None
    seed: int = 0
    stops: RiskStops = field(default_factory=RiskStops)
    parent_agent_id: str | None = None  # a supervisor session's child: funded from its sub-wallet
    label: str | None = None
    market: str = (
        "spot"  # F25: "futures" runs trade USDⓈ-M contracts, funded from the futures wallet
    )
    leverage: int | None = None  # F26: futures only; set on the run's account before its orders
    stop_on_liquidation: bool = False  # F26: futures bots end at their first liquidation


class ParentPort(Protocol):
    """A supervisor session as the live runs see it. `child_changed` saves the session inside the
    caller's transaction (its wallet and journal links); `reload` drops what a failed save left
    in memory."""

    def child_changed(self, agent_id: str, kind: str, detail: str) -> None: ...

    def reload(self, agent_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class RunView:
    record: LiveRunRecord
    performance: Performance
    current_value: Decimal | None
    price: Decimal | None
    open_orders: list[Order]
    fills: list[Fill]
    equity: list[EquityPoint]
    events: list[AccountEventRow]


@dataclass(frozen=True, slots=True)
class StopResult:
    view: RunView
    released: dict[str, Decimal]


def _not_found(run_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="live_not_found",
            message=f"No live run {run_id}.",
            hint="list the live runs with get_live",
            location="run_id",
        )
    )


def _limit_reached(limit: int) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="live_limit",
            message=f"{limit} live runs are already running; the limit is {limit}.",
            hint="stop one with stop_live first, or ask the person to raise the limit",
            location="strategy",
        )
    )


ORPHAN_START_NOTE = "orphan reservation from an interrupted start"
ORPHAN_STOP_NOTE = "orphan reservation from an interrupted stop"
_ZERO = Decimal(0)
_ALL_ROWS = 1_000_000  # a limit that reads every ledger row or run
_TRADE_CHECK_MS = 1_000  # the equity stop is checked on trade prices at most this often per run


def _run_ledger(
    time: int, run_id: str, amounts: Mapping[str, Decimal], kind: str
) -> list[LedgerRow]:
    """The run's own wallet rows: a reserve adds the amounts, a release takes them back out."""
    sign = Decimal(1) if kind == "reserve" else Decimal(-1)
    return [
        LedgerRow(time, f"live:{run_id}", kind, asset, sign * amount, Decimal(0))
        for asset, amount in amounts.items()
        if amount > 0
    ]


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


class LiveControl:
    def __init__(
        self,
        paper: PaperBook,
        store: LiveRunStore,
        sandbox: SandboxPort,
        source: ClosedCandleSource,
        strategies: StrategyService | None,
        clock: Callable[[], int],
        default_limit: int,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._paper = paper
        self._store = store
        self._sandbox = sandbox
        self._source = source
        self._strategies = strategies
        self._clock = clock
        self._default_limit = default_limit
        self._sleep = sleep
        self._runs: dict[str, LiveRun] = {}
        self._released: dict[str, dict[str, Decimal]] = {}
        self._trade_checks: dict[str, int] = {}
        self._pollers: dict[tuple[str, str], CandlePoller] = {}
        self._poll_tasks: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._tasks: set[asyncio.Task[object]] = set()
        self._hooked = False
        self._background = False
        self._parent: ParentPort | None = None
        self._futures: FuturesLive | None = None

    @property
    def running_ids(self) -> list[str]:
        return list(self._runs)

    def attach_parent(self, parent: ParentPort) -> None:
        """The supervisor sessions that own child runs. Set once, at start-up."""
        self._parent = parent

    def attach_futures(self, futures: FuturesLive) -> None:
        """The live futures that futures runs trade on and are funded from."""
        self._futures = futures

    def _futures_port(self) -> FuturesMatching:
        return futures_service(self._futures)

    def _is_futures(self, run_id: str) -> bool:
        run = self._runs.get(run_id)
        return run is not None and run.config.market == MARKET_FUTURES

    def children_value(self, agent_id: str, prices: Mapping[str, Decimal]) -> Decimal | None:
        """The current value of the session's running children, in quote units, or None while
        a child has no price yet: an unpriced child must not read as a loss."""
        total = _ZERO
        for run in self._children_of(agent_id):
            config = run.config
            price = prices.get(config.symbol) or self._paper.live.last_price(config.symbol)
            if price is None:
                return None
            total += _value(run, config.quote_asset, config.base_asset, price)
        return total

    async def stop_children(self, agent_id: str, close: bool) -> None:
        """Stop every running child of a session (its own stop or a total-loss breach)."""
        for run in self._children_of(agent_id):
            await run.stop(sell=close, reason="stopped with the supervisor", kind="stopped")

    async def children(self, agent_id: str) -> list[RunView]:
        await self._ready()
        return [await self.view(r.config.run_id) for r in self._store.of_parent(agent_id)]

    def starts_since(self, agent_id: str, since: int) -> int:
        return self._store.starts_since(agent_id, since)

    def running_children(self, agent_id: str) -> int:
        return len(self._children_of(agent_id))

    def _children_of(self, agent_id: str) -> list[LiveRun]:
        return [r for r in self._runs.values() if r.config.parent_agent_id == agent_id]

    def limit(self) -> int:
        stored = self._store.get_limit()
        return self._default_limit if stored is None else stored

    def set_limit(self, value: int) -> int:
        if not (1 <= value <= _MAX_LIMIT):
            raise shape_error("live_limit", f"the limit must be from 1 to {_MAX_LIMIT}")
        self._store.set_limit(value)
        return value

    async def start(self, req: StartRequest) -> RunView:
        await self._ready()
        timeframe = req.timeframe
        if timeframe not in TIMEFRAME_MS:
            raise shape_error("timeframe", f"timeframe must be one of {', '.join(TIMEFRAME_MS)}")
        if req.quote <= 0:
            raise shape_error("quote", "quote must be greater than 0")
        if req.base is not None and req.base < 0:
            raise shape_error("base", "base must not be negative")
        if req.parent_agent_id is not None and req.base:
            raise shape_error("base", "child runs take quote only from the session's free balance")
        validate_stops(req.stops)
        market = check_market(req.market)
        if market == MARKET_FUTURES and (req.parent_agent_id is not None or req.base):
            raise shape_error("market", "a futures run takes quote only, and no parent session")
        if market != MARKET_FUTURES and (req.leverage is not None or req.stop_on_liquidation):
            raise shape_error("market", "leverage and liquidation stops need a futures run")
        if req.leverage is not None and not 1 <= req.leverage <= 125:
            raise shape_error("leverage", "leverage must be a whole number from 1 to 125")
        info = self._paper.symbols.get(req.symbol)
        refuse_live(info)
        if info is None:
            raise unknown_symbol_error(req.symbol)
        if len(self._runs) >= self.limit():
            raise _limit_reached(self.limit())
        label, code = await self._code(req)
        params = dict(req.params or {})
        step = TIMEFRAME_MS[timeframe]
        now = self._clock()
        last = closed_time(now, step)
        candles = await self._source.fetch_candles(req.symbol, timeframe, last, last + step)
        if not candles:
            raise DomainError(
                ErrorInfo(
                    code="no_market_data",
                    message=f"No closed {timeframe} candle for {req.symbol} yet.",
                    hint="retry in a few seconds",
                    location="symbol",
                )
            )
        price = Decimal(str(candles[-1].c))
        _check_price_stops(req.stops, price)
        start_base = req.base or Decimal("0")
        run_id = f"L-{uuid.uuid4().hex[:8]}"
        env = self._env(info.symbol)
        session = await open_session(env, code, params, req.seed, timeframe, last + step)
        amounts = {info.quote_asset: req.quote}
        if start_base > 0:
            amounts[info.base_asset] = start_base
        futures = self._futures_port() if market == MARKET_FUTURES else None
        config = LiveRunConfig(
            run_id=run_id,
            created=now,
            label=req.label or label,
            code=code,
            params=params,
            seed=req.seed,
            symbol=info.symbol,
            timeframe=timeframe,
            quote_asset=info.quote_asset,
            base_asset=info.base_asset,
            start_quote=req.quote,
            start_base=start_base,
            start_value=req.quote + start_base * price,
            stops=req.stops,
            parent_agent_id=req.parent_agent_id,
            market=market,
            stop_on_liquidation=req.stop_on_liquidation,
        )
        starting = LiveRunState(
            status="starting",
            last_candle=last,
            wallet={},
            account=_empty_account(),
            matcher=MatcherState(frozenset(), {}, {}),
            processed=0,
            ended=None,
            stop_reason=None,
            error=None,
        )
        # The row comes first: a crash after the reservation leaves a starting row that
        # recovery can settle from the wallet's ledger rows.
        try:
            self._store.create(config, LiveChange(run_id, starting, [], [], [], [], []))
        except Exception:
            await session.close()
            raise
        reserved: list[Wallet] = []
        runs: list[LiveRun] = []
        marks: list[tuple[LiveRunState, WalletSnapshot]] = []

        parent = req.parent_agent_id

        def mutate() -> None:
            if futures is not None:
                return
            if parent is None:
                reserved.append(self._paper.wallets.reserve(run_id, amounts))
            else:
                source = _owner_of(parent)
                reserved.append(self._paper.wallets.reserve_from(run_id, source, amounts))
            self._paper.note_ledger(_run_ledger(self._clock(), run_id, amounts, "reserve"))

        def running_row() -> LiveChange:
            running = replace(starting, status="running")
            wallet = reserved[0] if reserved else Wallet()
            run = LiveRun(env, LiveRunRecord(config, running), wallet, session, futures)
            change, state, wallet = run.start_change()
            runs.append(run)
            marks.append((state, wallet))
            return change

        def announce() -> None:
            if parent is not None and self._parent is not None:
                detail = f"{run_id} started: {config.label} on {info.symbol}"
                self._parent.child_changed(parent, "child_start", detail)

        try:
            if futures is not None:
                futures.fund(run_id, req.quote)
                if req.leverage is not None:
                    futures.set_leverage(run_id, info.symbol, req.leverage)
            self._unit("reserve", mutate, running_row, announce)
        except Exception:
            if futures is None:
                self._paper.wallets.drop(run_id)
            else:
                self._release_futures_quietly(run_id)
            await session.close()
            if parent is not None and self._parent is not None:
                self._parent.reload(parent)
            self._settle_start(config, "start_failed")
            raise
        run = runs[0]
        run.mark_started(*marks[0])
        run.attach()
        self._runs[run_id] = run
        await self._paper.live.watch(info.symbol)
        self._register(run)
        return await self.view(run_id)

    async def liquidation_price(self, run_id: str) -> Decimal | None:
        """F26: the liquidation price of the open leg of a futures run (None when flat or spot)."""
        await self._ready()
        record = self._store.load(run_id)
        if record is None or record.config.market != MARKET_FUTURES:
            return None
        views = self._futures_port().position_views(run_id, record.config.symbol)
        for view in views:
            if view.liquidation_price is not None:
                return view.liquidation_price
        return None

    async def view(self, run_id: str) -> RunView:
        await self._ready()
        record = self._store.load(run_id)
        if record is None:
            raise _not_found(run_id)
        config = record.config
        price = self._paper.live.last_price(config.symbol)
        run = self._runs.get(run_id)
        current: Decimal | None = None
        if run is not None and run.running and price is not None:
            current = _value(run, config.quote_asset, config.base_asset, price)
        equity = self._store.equity(run_id)
        points = list(equity)
        if current is not None:
            points.append(EquityPoint(self._clock(), current))
        fills = list(record.state.account.fills)
        return RunView(
            record=record,
            performance=self._performance(record, points, fills),
            current_value=current,
            price=price,
            open_orders=[o for o in record.state.account.orders if o.status in _OPEN],
            fills=fills,
            equity=points,
            events=self._store.events(run_id),
        )

    async def runs(self, limit: int = 20) -> list[RunView]:
        await self._ready()
        return [await self.view(r.config.run_id) for r in self._store.runs(limit)]

    async def stop(self, run_id: str, close: bool) -> StopResult:
        await self._ready()
        run = self._runs.get(run_id)
        if run is not None:
            await run.stop(sell=close, reason="stopped by request", kind="stopped")
        view = await self.view(run_id)
        return StopResult(view, self._released.pop(run_id, {}))

    async def recover(self) -> list[str]:
        """Settle what a restart left behind, then reattach each running run. A run marked
        running that holds no reservation is stopped as recovered. A finished run that still
        holds funds gets them back. Missed candles replay on the next poll."""
        await self._ready()
        recovered: list[str] = []
        for record in self._store.starting():
            self._settle_start(record.config, "interrupted_start")
        for record in self._store.runs(_ALL_ROWS):
            if record.state.status == "running":
                continue
            held = self._held(record.config.run_id)
            if held:
                self._release_orphan(record, held)
        for record in self._store.active():
            config = record.config
            info = self._paper.symbols.get(config.symbol)
            if info is None:
                continue
            if config.market == MARKET_FUTURES:
                run = LiveRun(
                    self._env(config.symbol), record, Wallet(), None, self._futures_port()
                )
                run.attach()
                self._runs[config.run_id] = run
                await self._paper.live.watch(config.symbol)
                self._register(run)
                recovered.append(config.run_id)
                continue
            if not self._held(config.run_id):
                self._end_recovered(record)
                continue
            wallet = _wallet_of(record.state)
            self._paper.wallets.adopt(config.run_id, wallet)
            run = LiveRun(self._env(config.symbol), record, wallet, None)
            run.attach()
            self._runs[config.run_id] = run
            await self._paper.live.watch(config.symbol)
            self._register(run)
            recovered.append(config.run_id)
        return recovered

    async def poll_all(self) -> None:
        """Poll every candle feed once. The production loop calls this at each boundary."""
        for poller in list(self._pollers.values()):
            await poller.poll()

    def start_background(self) -> None:
        self._background = True
        for key, poller in self._pollers.items():
            self._start_task(key, poller)

    async def close(self) -> None:
        pending: list[asyncio.Task[object]] = [*self._poll_tasks.values(), *self._tasks]
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._poll_tasks = {}

    async def _ready(self) -> None:
        await self._paper.ensure_started()
        if not self._hooked:
            self._paper.live.add_on_trade(self._on_trade)
            self._hooked = True

    async def _code(self, req: StartRequest) -> tuple[str, str]:
        if req.code is not None:
            return "inline", req.code
        if req.strategy is not None:
            if self._strategies is None:
                raise shape_error("strategy", "saved strategies are not available here")
            resolved = await self._strategies.resolve(req.strategy)
            return f"{resolved.name}@{resolved.version}", resolved.code
        raise shape_error("strategy", "give a saved strategy name or the code")

    def _env(self, symbol: str) -> RunEnv:
        info = self._paper.symbols[symbol]
        return RunEnv(
            store=self._store,
            sandbox=self._sandbox,
            source=self._source,
            live=self._paper.live,
            clock=self._clock,
            info=info,
            symbols=self._paper.symbols,
            fees=self._paper.fees,
            finish=self._finish,
            hold=self._paper.hold,
            on_finish=self._finished,
        )

    def _unit(
        self,
        kind: str,
        mutate: Callable[[], None],
        change: Callable[[], LiveChange],
        after: Callable[[], None] | None = None,
    ) -> None:
        """Apply a wallet change and save the run's row in one transaction. `after` saves more in
        the same transaction (a supervisor session's wallet and journal). On failure nothing is
        saved and the paper book reloads from disk."""

        def also() -> None:
            self._store.commit(change())
            if after is not None:
                after()

        try:
            with self._store.unit():
                self._paper.write(kind, mutate, also=also)
        except Exception:
            self._paper.reload()
            raise

    def _finish(self, run_id: str, change: LiveChange) -> dict[str, Decimal]:
        """Return the run's funds (to spot, or to its session's sub-wallet for a child) and save
        its final state, in one transaction. A futures run gives its free quote back to the
        futures wallet instead."""
        if self._is_futures(run_id):
            moved = self._release_futures(run_id)
            self._unit("release", lambda: None, lambda: change)
            self._released[run_id] = moved
            return moved
        parent = self._parent_of(run_id)
        held = self._paper.wallets.release_plan(run_id)
        moved = dict(held)

        def go() -> None:
            self._return(run_id, parent, held)
            self._paper.note_ledger(_run_ledger(self._clock(), run_id, held, "release"))

        def after() -> None:
            if parent is not None and self._parent is not None:
                detail = f"{run_id} stopped: {change.state.stop_reason}"
                self._parent.child_changed(parent, "child_stop", detail)

        try:
            self._unit("release", go, lambda: change, after)
        except Exception:
            if parent is not None and self._parent is not None:
                self._parent.reload(parent)  # the session's in-memory state back to its saved one
            raise
        self._paper.wallets.drop(run_id)
        self._released[run_id] = moved
        return moved

    def _parent_of(self, run_id: str) -> str | None:
        run = self._runs.get(run_id)
        if run is not None:
            return run.config.parent_agent_id
        record = self._store.load(run_id)
        return None if record is None else record.config.parent_agent_id

    def _return(self, run_id: str, parent: str | None, held: Mapping[str, Decimal]) -> None:
        """Move a run's free funds back: to spot, or to the session it was funded from."""
        for asset, amount in held.items():
            if parent is None:
                self._paper.wallets.top_up(asset, amount)
            else:
                self._paper.wallets.credit_reserved(_owner_of(parent), asset, amount)

    def _release_futures(self, run_id: str) -> dict[str, Decimal]:
        """Give a futures run's free quote back to the futures wallet. Nothing moves while it
        holds positions or open orders: their margin stays with the run."""
        futures = self._futures_port()
        account = futures.account(run_id)
        if account.positions() or account.open_orders():
            return {}
        amount = futures.release(run_id)
        return {account.quote_asset: amount} if amount > Decimal(0) else {}

    def _release_futures_quietly(self, run_id: str) -> None:
        with contextlib.suppress(DomainError):
            self._release_futures(run_id)

    def _held(self, run_id: str) -> dict[str, Decimal]:
        """The free funds the run's wallet rows still add up to. Empty when nothing is held."""
        net: dict[str, Decimal] = {}
        for row in self._paper.ledger(f"live:{run_id}", _ALL_ROWS, 0):
            net[row.asset] = net.get(row.asset, _ZERO) + row.free_delta
        return {a: v for a, v in net.items() if v > _ZERO}

    def _settle(
        self,
        run_id: str,
        held: dict[str, Decimal],
        note: str,
        change: LiveChange,
        parent: str | None = None,
    ) -> None:
        """Return whatever is held and save `change`, in one transaction."""
        if not held:
            self._store.commit(change)
            return
        now = self._clock()
        rows = [
            LedgerRow(now, f"live:{run_id}", "release", a, -v, _ZERO, note=note)
            for a, v in held.items()
        ]

        def go() -> None:
            self._return(run_id, parent, held)
            self._paper.note_ledger(rows)

        self._unit("release", go, lambda: change)

    def _settle_start(self, config: LiveRunConfig, reason: str) -> None:
        """A start that did not finish: return what it holds and mark the run failed."""
        run_id = config.run_id
        if config.market == MARKET_FUTURES:
            self._release_futures_quietly(run_id)
        record = self._store.load(run_id)
        if record is None:
            return
        now = self._clock()
        held = self._held(run_id)
        error = ErrorInfo(code=reason, message="the run did not start")
        state = replace(record.state, status="failed", ended=now, stop_reason=reason, error=error)
        detail = f"start failed ({reason}); returned to spot: {_amounts(held) or 'nothing'}"
        event = AccountEventRow(now, "failed", detail)
        failed = draft(EventKind.RUN_FAILED, now, run_id, f"start failed ({reason})")
        self._settle(
            run_id,
            held,
            ORPHAN_START_NOTE,
            LiveChange(run_id, state, [], [], [], [event], [], [failed]),
            config.parent_agent_id,
        )

    def _end_recovered(self, record: LiveRunRecord) -> None:
        """A run marked running that holds no reservation: stop it as recovered."""
        now = self._clock()
        state = replace(
            record.state, status="stopped", ended=now, stop_reason="recovered", error=None
        )
        event = AccountEventRow(now, "stopped", "recovered: no reservation was held at restart")
        stopped = draft(EventKind.RUN_STOPPED, now, record.config.run_id, "recovered at restart")
        self._store.commit(
            LiveChange(record.config.run_id, state, [], [], [], [event], [], [stopped])
        )

    def _release_orphan(self, record: LiveRunRecord, held: dict[str, Decimal]) -> None:
        """A finished run that still holds funds (an interrupted stop): give them back."""
        now = self._clock()
        event = AccountEventRow(now, "released", f"orphan reservation: {_amounts(held)} to spot")
        change = LiveChange(record.config.run_id, record.state, [], [], [], [event], [])
        self._settle(
            record.config.run_id, held, ORPHAN_STOP_NOTE, change, record.config.parent_agent_id
        )

    def _register(self, run: LiveRun) -> None:
        config = run.config
        key = (config.symbol, config.timeframe)
        poller = self._pollers.get(key)
        if poller is None:
            poller = CandlePoller(
                config.symbol, config.timeframe, self._source, self._clock, self._sleep
            )
            self._pollers[key] = poller
            self._start_task(key, poller)
        poller.add(run)

    def _start_task(self, key: tuple[str, str], poller: CandlePoller) -> None:
        if not self._background or key in self._poll_tasks:
            return
        self._poll_tasks[key] = asyncio.get_running_loop().create_task(poller.run())

    def _equity_check_due(self, run_id: str, time: int) -> bool:
        last = self._trade_checks.get(run_id)
        if last is not None and time - last < _TRADE_CHECK_MS:
            return False
        self._trade_checks[run_id] = time
        return True

    def _finished(self, run: LiveRun) -> None:
        config = run.config
        self._runs.pop(config.run_id, None)
        self._trade_checks.pop(config.run_id, None)
        poller = self._pollers.get((config.symbol, config.timeframe))
        if poller is not None:
            poller.remove(run)

    def _on_trade(self, trade: PublicTrade) -> None:
        for run in list(self._runs.values()):
            if not run.running or run.config.symbol != trade.symbol:
                continue
            hit = price_hit(run.config.stops, trade.price)
            if hit is None and self._equity_check_due(run.config.run_id, trade.time):
                value = _value(run, run.config.quote_asset, run.config.base_asset, trade.price)
                hit = equity_hit(run.config.stops, run.config.start_value, value)
            if hit is None and run.liquidated():
                task = asyncio.get_running_loop().create_task(
                    run.stop(
                        sell=False,
                        reason="liquidation",
                        kind="liquidation",
                        detail="the position was liquidated; the bot stops",
                    )
                )
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
                continue
            if hit is None:
                continue
            task = asyncio.get_running_loop().create_task(
                run.stop(
                    sell=True,
                    reason=f"risk_stop:{hit.reason}",
                    kind="risk_stop",
                    detail=hit.detail,
                )
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _performance(
        self, record: LiveRunRecord, points: list[EquityPoint], fills: list[Fill]
    ) -> Performance:
        config = record.config
        realized = realized_by_quote(fills, self._paper.symbols).get(config.quote_asset)
        ended = record.state.ended if record.state.ended is not None else self._clock()
        periods = _DAYS_PER_YEAR * _DAY_MS / TIMEFRAME_MS[config.timeframe]
        return performance(
            config.start_value,
            [(p.time, p.equity) for p in points],
            Decimal("0") if realized is None else realized,
            fills,
            max(0, ended - config.created),
            periods,
        )


def _amounts(amounts: Mapping[str, Decimal]) -> str:
    return ", ".join(f"{fmt_decimal(v)} {a}" for a, v in sorted(amounts.items()))


def _owner_of(agent_id: str) -> str:
    """The owner of a supervisor session's sub-wallet (see agent_run.agent_key)."""
    return f"agent:{agent_id}"


def _check_price_stops(stops: RiskStops, price: Decimal) -> None:
    """A price stop on the wrong side of the current price would fire at once: refuse it."""
    if stops.stop_below is not None and stops.stop_below >= price:
        raise _stop_error("stop_below", "under", price)
    if stops.stop_above is not None and stops.stop_above <= price:
        raise _stop_error("stop_above", "above", price)


def _stop_error(field: str, side: str, price: Decimal) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="invalid_request",
            message=f"{field} is not {side} the current price",
            hint=f"{field} must be {side} the current price {fmt_decimal(price)}",
            location=field,
        )
    )


def _value(run: LiveRun, quote: str, base: str, price: Decimal) -> Decimal:
    quote_total = run.wallet.balance(quote).total
    base_total = run.wallet.balance(base).total
    return quote_total + base_total * price
