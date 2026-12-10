"""One agent session at run time (F31): its sub-wallet, its account on the shared matcher, its
wake-ups, its limits and its journal.

Wake-ups come from the candle poller of each symbol at the wake timeframe. A due wake with no
decision yet is merged into the open one. Own fills and expiries also wake the session. Each
change is one store transaction, with the feed events it causes. A failed save reloads the
session from the store, so memory and disk agree again.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Protocol

from papertrading.application.futures_requests import closing_request
from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.ports import (
    TIMEFRAME_MS,
    AccountEventRow,
    AgentChange,
    AgentConfig,
    AgentRecord,
    AgentState,
    AgentStore,
    DecisionRecord,
    LedgerRow,
    StreamState,
)
from papertrading.bots.rebalance import (
    Plan,
    Setup,
    ioc_request,
    is_decision_wake,
    plan_rebalance,
    setup_from_json,
)
from papertrading.domain.agent.journal import NON_DECISIONS, DecisionInput
from papertrading.domain.agent.limits import (
    Allowed,
    Facts,
    Limits,
    OrderIntent,
    Refusal,
    check_order,
    daily_loss_floor,
    daily_loss_hit,
    hits_pause,
    liquidation_distance_pct,
    total_loss_hit,
)
from papertrading.domain.agent.session import (
    DRIVER_BUILTIN,
    DRIVER_REBALANCE,
    KIND_SUPERVISE,
    PERSON,
    SILENT_PAUSE,
    SILENT_WARN,
    PauseReason,
    Status,
    may_resume,
    next_utc_midnight,
    resume_refusal,
    utc_day_start,
)
from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal, shape_error
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import PositionMode
from papertrading.domain.exchange.futures_account import (
    FuturesAccount,
    FuturesPreview,
    PositionView,
)
from papertrading.domain.exchange.rules import round_qty
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.live.events import EventKind, FeedDraft, draft, fill_drafts, status_drafts
from papertrading.domain.live.risk import RiskStops, equity_hit, price_hit
from papertrading.domain.models import (
    Candle,
    Fill,
    Order,
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
)

_ZERO = Decimal(0)
_OPEN = (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)
_BOOK_WAIT_S = 8.0
_BOOK_POLL_S = 0.1
HOUR_MS = 3_600_000
_TRADE_CHECK_MS = 1_000
_EVENT_FEED: dict[str, EventKind] = {
    "stopped": EventKind.AGENT_STOPPED,
    "paused": EventKind.AGENT_PAUSED,
    "resumed": EventKind.AGENT_RESUMED,
    "wake": EventKind.AGENT_WAKE,
    "silent": EventKind.AGENT_DRIVER_SILENT,
    "limits": EventKind.AGENT_LIMITS,
    "decision": EventKind.AGENT_DECISION,
    "gap": EventKind.GAP,
}


def agent_key(agent_id: str) -> str:
    """The owner of the session's account, its wallet and its ledger rows."""
    return f"agent:{agent_id}"


@dataclass(frozen=True, slots=True)
class AgentEnv:
    store: AgentStore
    live: LiveMatchingService
    clock: Callable[[], int]
    info: Mapping[str, SymbolInfo]
    fees: Mapping[str, FeeSchedule]
    finish: Callable[[str, AgentChange], dict[str, Decimal]]
    hold: Callable[[], AbstractContextManager[None]]
    on_finish: Callable[["AgentRun"], None]
    wakeup: Callable[[str], None]
    children_value: Callable[[str, Mapping[str, Decimal]], Decimal | None]  # None: unpriced
    stop_children: Callable[[str, bool], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Action:
    """A stop (sells first when `close`) or a pause, decided on a trade price."""

    kind: str
    reason: str
    detail: str
    close: bool = True


def _snapshot(wallet: Wallet) -> dict[str, tuple[Decimal, Decimal]]:
    return {b.asset: (b.free, b.locked) for b in wallet.balances()}


def _copies(orders: Sequence[Order]) -> dict[int, Order]:
    return {o.order_id: replace(o) for o in orders}


def _join(pending: str | None, trigger: str) -> str:
    parts = set(pending.split("+")) if pending else set()
    parts.add(trigger)
    return "+".join(sorted(parts))


def _decision_trigger(pending: str | None) -> str:
    parts = set(pending.split("+")) if pending else set()
    for name in ("wake", "event"):
        if name in parts:
            return name
    return "manual"


class FuturesPort(Protocol):
    """The futures side of a futures session (F25): its owner's account, the marks and the orders.
    FuturesMatching is the implementation."""

    def account(self, owner: str) -> FuturesAccount: ...

    def mark(self, symbol: str) -> Decimal | None: ...

    def attach(self, owner: str, on_change: Callable[[], None] | None = None) -> str: ...

    def position_views(self, owner: str, symbol: str | None = None) -> list[PositionView]: ...

    async def place(self, owner: str, req: OrderRequest) -> Order: ...

    async def cancel(self, owner: str, order_id: int) -> Order: ...


class AgentRun:
    def __init__(
        self,
        env: AgentEnv,
        record: AgentRecord,
        wallet: Wallet,
        futures: FuturesPort | None = None,
    ) -> None:
        self._env = env
        self._futures = futures
        self.config: AgentConfig = record.config
        self.state: AgentState = record.state
        self._wallet = wallet
        self.key = agent_key(record.config.agent_id)
        self._account = Account(wallet, env.info, env.fees, owner_id=self.key)
        self._account.restore(record.state.account)
        self._lock = asyncio.Lock()
        self._busy = False
        self._alert_wake = False
        self._events: list[AccountEventRow] = []
        self._feed: list[FeedDraft] = []
        self._equity: list[EquityPoint] = []
        self._decisions: list[DecisionRecord] = []
        self._config_changed = False
        self._persisted_orders = _copies(record.state.account.orders)
        self._persisted_status = {o.order_id: o.status for o in record.state.account.orders}
        self._persisted_fills = self._saved_fill_count(record.state)
        self._persisted_wallet = _snapshot(wallet)
        self._persisted_matcher = record.state.matcher
        self._last_trade_check: int | None = None
        self._stop_pending: Action | None = None
        self._attached = False

    @property
    def agent_id(self) -> str:
        return self.config.agent_id

    @property
    def account(self) -> Account:
        return self._account

    @property
    def wallet(self) -> Wallet:
        return self._wallet

    @property
    def limits(self) -> Limits:
        return self.config.limits

    @property
    def running(self) -> bool:
        return self.state.status == Status.RUNNING

    @property
    def live(self) -> bool:
        return self.state.status in (Status.RUNNING, Status.PAUSED)

    @property
    def last_candle(self) -> int | None:
        return self.state.last_candle

    @property
    def market(self) -> str:
        return self.config.market

    def attach(self) -> None:
        if self._futures is not None:
            self._futures.attach(self.key, self.persist)
            self._attached = True
            return
        self._env.live.attach(self.key, self._account, self.persist)
        self._env.live.restore_of(self.key, self.state.matcher)
        self._attached = True

    def start_change(self, now: int) -> AgentChange:
        """The save that marks a new session running. It is written with its reservation."""
        wallet = _snapshot(self._wallet)
        state = replace(self._current(wallet), status=Status.RUNNING)
        self.state = state
        event = AccountEventRow(now, "started", f"with {self.budget_text()}")
        feed = draft(EventKind.AGENT_STARTED, now, self.key, f"{self.agent_id} started")
        return AgentChange(self.agent_id, state, [], [], [], [event], [], [feed], [])

    def mark_started(self, state: AgentState) -> None:
        self._mark(state, _snapshot(self._wallet))

    def budget_text(self) -> str:
        return f"{fmt_decimal(self.config.budget)} {self.config.quote_asset}"

    # Market facts

    def price_of(self, symbol: str) -> Decimal | None:
        price = self._env.live.last_price(symbol)
        return self.state.prices.get(symbol) if price is None else price

    def _reference_price(self, symbol: str) -> Decimal | None:
        """The futures mark of a futures session (else the spot price), or the spot price."""
        if self._futures is not None:
            mark = self._futures.mark(symbol)
            if mark is not None:
                return mark
        return self.price_of(symbol)

    def equity(self) -> Decimal | None:
        return self._equity_with({})

    def _equity_with(self, override: Mapping[str, Decimal]) -> Decimal | None:
        if self._futures is not None:
            return self._futures_equity(override)
        total = self._wallet.balance(self.config.quote_asset).total
        for symbol in self.config.symbols:
            price = override.get(symbol, self.price_of(symbol))
            if price is None:
                return None
            total += self._base_total(symbol) * price
        if self.config.kind == KIND_SUPERVISE:
            prices = {s: p for s in self.config.symbols if (p := self.price_of(s)) is not None}
            children = self._env.children_value(self.agent_id, {**prices, **override})
            if children is None:
                return None
            total += children
        return total

    def _futures_equity(self, override: Mapping[str, Decimal]) -> Decimal | None:
        if self._futures is None:
            return None
        marks: dict[str, Decimal] = {}
        for symbol in self.config.symbols:
            price = override.get(symbol, self._reference_price(symbol))
            if price is None:
                return None
            marks[symbol] = price
        return self._futures.account(self.key).equity(marks)

    def _base_total(self, symbol: str) -> Decimal:
        return self._wallet.balance(self._env.info[symbol].base_asset).total

    def position_value(self, symbol: str) -> Decimal:
        if self._futures is not None:
            return sum((v.margin for v in self._futures.position_views(self.key, symbol)), _ZERO)
        price = self.price_of(symbol)
        return _ZERO if price is None else self._base_total(symbol) * price

    def orders_last_hour(self, now: int) -> int:
        return sum(1 for o in self._orders_now() if o.time > now - HOUR_MS)

    def _orders_now(self) -> list[Order]:
        if self._futures is None:
            return list(self._account.state().orders)
        account = self._futures.account(self.key)
        return [*account.history(), *account.open_orders()]

    def _open_orders_now(self) -> list[Order]:
        if self._futures is None:
            return self._account.open_orders()
        return self._futures.account(self.key).open_orders()

    def _saved_fill_count(self, state: AgentState) -> int:
        if self._futures is None:
            return len(state.account.fills)
        return len(self._fills_now())

    def _fills_now(self) -> list[Fill]:
        """The session's fills: its spot account's, or its futures account's (F25)."""
        if self._futures is None:
            return self._account.fills()
        return self._futures.account(self.key).fills()

    def _order_now(self, order_id: int) -> Order:
        if self._futures is None:
            return self._account.order(order_id)
        return self._futures.account(self.key).order(order_id)

    def _fresh(self, symbol: str) -> bool:
        if self._futures is not None:
            return self._futures.mark(symbol) is not None
        return self._env.live.status(symbol).state is StreamState.LIVE

    def loss_left_today(self, equity: Decimal) -> Decimal:
        return equity - daily_loss_floor(self.limits, self.state.day_equity)

    # Wake-ups

    async def on_candles(self, symbol: str, candles: list[Candle], now: int) -> None:
        """The closed candles of one symbol. Only the newest one matters: missed wake-ups are
        not replayed, they become one gap event."""
        if not candles or not self.live:
            return
        newest = max(candles, key=lambda c: c.t)
        async with self._lock:
            self._busy = True
            try:
                self._prices_update(symbol, newest)
                if newest.t > (self.state.last_candle or -1):
                    self._wake_candle(newest, now)
                self._daily_resume(now)
                self._sample(now)
                self._save("candle")
            finally:
                self._busy = False
        await self.run_pending()

    async def on_price_candle(self, symbol: str, candle: Candle, now: int) -> None:
        """A supervisor's closed one-minute candle: its prices and its loss limits, between its
        4 h wake-ups. It wakes nothing."""
        if not self.live or self.config.kind != KIND_SUPERVISE:
            return
        async with self._lock:
            self._busy = True
            try:
                self._prices_update(symbol, candle)
                self._sample(now)
                self._save("price")
            finally:
                self._busy = False
        await self.run_pending()

    def _prices_update(self, symbol: str, candle: Candle) -> None:
        prices = dict(self.state.prices)
        prices[symbol] = Decimal(str(candle.c))
        self.state = replace(self.state, prices=prices)

    def _wake_candle(self, candle: Candle, now: int) -> None:
        step = TIMEFRAME_MS[self.config.timeframe]
        last = self.state.last_candle
        if last is not None and candle.t - last > step:
            missed = (candle.t - last) // step - 1
            hours = (candle.t - last) / HOUR_MS
            self._event("gap", f"{hours:.1f} h without a wake; {missed} wake-ups were not replayed")
        self.state = replace(
            self.state,
            last_candle=candle.t,
            wakes=self.state.wakes + 1,
            prev_wake=self.state.wake_time,
            wake_time=now,
        )
        self._wake("wake", now)

    def _wake(self, trigger: str, now: int) -> None:
        """A wake-up is a new agent_wake event, or a merge into the open one. Only the wake
        timeframe counts towards the driver-silent checks."""
        if not self.running:
            return
        if self.state.pending is None:
            self._event(
                "wake", f"wake {self.state.wakes} ({trigger}) on {', '.join(self.config.symbols)}"
            )
        state = replace(self.state, pending=_join(self.state.pending, trigger))
        if trigger == "wake":
            state = replace(state, unanswered=state.unanswered + 1)
        self.state = state
        if trigger == "wake" and state.unanswered == SILENT_WARN:
            self._event("silent", f"{SILENT_WARN} wake-ups in a row without a decision")
        if trigger == "wake" and state.unanswered == SILENT_PAUSE and self.config.silent_pause:
            self._pause(
                PauseReason.DRIVER_SILENT, now, f"{SILENT_PAUSE} wake-ups without a decision"
            )

    def _daily_resume(self, now: int) -> None:
        if (
            self.state.status == Status.PAUSED
            and self.state.pause_reason in (PauseReason.DAILY_LOSS, PauseReason.CAPS)
            and self.state.resume_at is not None
            and now >= self.state.resume_at
        ):
            self._resume_state(now, "the daily window reset at 00:00 UTC")

    def _sample(self, now: int) -> None:
        """Record the equity, roll the day's reference, and check the loss limits."""
        equity = self.equity()
        if equity is None:
            return
        day = utc_day_start(now)
        if self.state.day_start != day:
            self.state = replace(self.state, day_start=day, day_equity=equity)
        self._equity.append(EquityPoint(now, equity))
        if not self.running:
            return
        if total_loss_hit(self.limits, self.config.start_value, equity):
            detail = f"equity {fmt_decimal(equity)} reached the total loss limit"
            self._stop_pending = Action("stop", "risk_stop:total_loss", detail, self._stop_close())
        elif (action := self._equity_stop(equity)) is not None:
            self._stop_pending = action
        elif daily_loss_hit(self.limits, self.state.day_equity, equity):
            self._pause(PauseReason.DAILY_LOSS, now, "daily loss limit reached")

    def queue_trade_action(self, symbol: str, price: Decimal, now: int) -> bool:
        """Queue the stop or pause due on a public trade price. True when one was queued; the
        caller then runs `run_pending`. Nothing is queued while one is already waiting."""
        if self._stop_pending is not None or not self.running:
            return False
        if symbol not in self.config.symbols:
            return False
        action = self._trade_action(symbol, price, now)
        self._stop_pending = action
        return action is not None

    def _trade_action(self, symbol: str, price: Decimal, now: int) -> Action | None:
        hit = price_hit(_levels(self.config, symbol), price)
        if hit is not None:
            return Action("stop", f"risk_stop:{hit.reason}", hit.detail)
        if self._last_trade_check is not None and now - self._last_trade_check < _TRADE_CHECK_MS:
            return None
        self._last_trade_check = now
        equity = self._equity_with({symbol: price})
        if equity is None:
            return None
        if total_loss_hit(self.limits, self.config.start_value, equity):
            detail = f"equity {fmt_decimal(equity)} reached the total loss limit"
            return Action("stop", "risk_stop:total_loss", detail, self._stop_close())
        action = self._equity_stop(equity)
        if action is not None:
            return action
        if daily_loss_hit(self.limits, self.state.day_equity, equity):
            return Action("pause", PauseReason.DAILY_LOSS, "daily loss limit reached", close=False)
        return None

    def _equity_stop(self, equity: Decimal) -> Action | None:
        """The profit target or loss limit of the session, against its starting value."""
        setup = self.setup
        if setup is not None:
            stops = RiskStops(
                stop_loss_pct=setup.stop_loss_pct, take_profit_pct=setup.take_profit_pct
            )
        elif self.config.take_profit_pct is not None:
            stops = _profit(self.config.take_profit_pct)
        else:
            return None
        hit = equity_hit(stops, self.config.start_value, equity)
        if hit is None:
            return None
        return Action("stop", f"risk_stop:{hit.reason}", hit.detail, close=self._stop_close())

    def _stop_close(self) -> bool:
        """Whether a stop sells the coins first: always, except a rebalance session with
        sell-all off, whose coins go back to spot."""
        setup = self.setup
        return True if setup is None else setup.sell_all

    @property
    def setup(self) -> Setup | None:
        """The rebalance setup of a bot.rebalance session, else None."""
        if self.config.rebalance is None:
            return None
        return setup_from_json(self.config.rebalance)

    def queue_wake(self, symbol: str, now: int) -> bool:
        """A price alert fired on one of this session's symbols: queue a wake. True when one was
        queued; the caller then runs `run_pending`."""
        if self._alert_wake or not self.running or symbol not in self.config.symbols:
            return False
        self._alert_wake = True
        return True

    async def run_pending(self) -> None:
        """Carry out the queued alert wake, stop or pause, if there is one."""
        if self._alert_wake:
            self._alert_wake = False
            async with self._lock:
                self._busy = True
                try:
                    self._wake("event", self._env.clock())
                    self._save("alert")
                finally:
                    self._busy = False
        action, self._stop_pending = self._stop_pending, None
        if action is None:
            return
        if action.kind == "pause":
            await self.pause(PauseReason.DAILY_LOSS, self._env.clock(), action.detail)
        elif self.config.kind == KIND_SUPERVISE and action.reason == "risk_stop:total_loss":
            # A supervisor's total loss stops every child with close, then pauses the session.
            await self.stop_children_for_loss()
            await self.pause(PauseReason.TOTAL_LOSS, self._env.clock(), action.detail)
        else:
            await self.stop(close=action.close, reason=action.reason, detail=action.detail)

    async def stop_children_for_loss(self) -> None:
        await self._env.stop_children(self.agent_id, True)

    def child_changed(self, kind: str, detail: str) -> None:
        """A child run started or stopped: link it to the next decision, save the session in the
        caller's transaction, and wake the session on a stop (a child's own risk stop included)."""
        if not self.live:
            return
        now = self._env.clock()
        run_id = detail.split(" ", 1)[0]
        self._event(kind, detail)
        if run_id not in self.state.children:
            self.state = replace(self.state, children=(*self.state.children, run_id))
        if kind == "child_stop":
            self._wake("event", now)
        self._save(kind)

    def reload_after_failed_save(self) -> None:
        self._reload()

    async def refuse(self, refusal: Refusal, now: int) -> None:
        async with self._lock:
            self._busy = True
            try:
                self._refuse(refusal, now)
            finally:
                self._busy = False

    # Orders

    async def place(self, req: OrderRequest, now: int) -> Order:
        async with self._lock:
            tagged = replace(req, source=OrderSource.AGENT, source_id=self.agent_id)
            self._busy = True
            try:
                self._gate([tagged], now)
                order = await self._place_order(tagged)
                self._save("order")
                return order
            finally:
                self._busy = False

    async def _place_order(self, req: OrderRequest) -> Order:
        if self._futures is not None:
            return await self._futures.place(self.key, req)
        return await self._env.live.place_for(self.key, req)

    async def _cancel_order(self, order_id: int) -> Order:
        if self._futures is not None:
            return await self._futures.cancel(self.key, order_id)
        return await self._env.live.cancel_for(self.key, order_id)

    async def place_oco(
        self, above: OrderRequest, below: OrderRequest, now: int
    ) -> tuple[Order, Order]:
        if self._futures is not None:
            raise shape_error("type", "OCO orders are not available for futures yet (F26)")
        async with self._lock:
            up = replace(above, source=OrderSource.AGENT, source_id=self.agent_id)
            down = replace(below, source=OrderSource.AGENT, source_id=self.agent_id)
            self._busy = True
            try:
                self._gate([up, down], now)
                pair = await self._env.live.place_oco_for(self.key, up, down)
                self._save("order")
                return pair
            finally:
                self._busy = False

    async def place_list(
        self, working: OrderRequest, pending: Sequence[OrderRequest], now: int
    ) -> tuple[Order, ...]:
        if self._futures is not None:
            raise shape_error("type", "OTO and OTOCO lists are not available for futures")
        async with self._lock:
            up = replace(working, source=OrderSource.AGENT, source_id=self.agent_id)
            downs = [replace(p, source=OrderSource.AGENT, source_id=self.agent_id) for p in pending]
            self._busy = True
            try:
                self._gate([up, *downs], now)
                legs = await self._env.live.place_list_for(self.key, up, tuple(downs))
                self._save("order")
                return legs
            finally:
                self._busy = False

    async def cancel(self, order_id: int) -> Order:
        """Cancels are free: they do not count towards the order limits."""
        async with self._lock:
            self._busy = True
            try:
                self._order_now(order_id)
                order = await self._cancel_order(order_id)
                self.state = replace(self.state, cancelled=(*self.state.cancelled, order_id))
                self._save("cancel")
                return order
            finally:
                self._busy = False

    def _gate(self, reqs: Sequence[OrderRequest], now: int) -> None:
        if self.config.kind == KIND_SUPERVISE:
            raise DomainError(
                ErrorInfo(
                    code="supervisor_no_orders",
                    message=f"{self.agent_id} is a supervisor; it places no orders.",
                    hint="start a child run with start_child instead",
                    location="agent_id",
                )
            )
        if self.state.status != Status.RUNNING:
            paused = self.state.status == Status.PAUSED
            raise DomainError(
                ErrorInfo(
                    code="agent_paused" if paused else "agent_stopped",
                    message=f"{self.agent_id} is {self.state.status}; it accepts no new orders.",
                    hint="resume the session first" if paused else "start a new session",
                    location="agent_id",
                )
            )
        for req in reqs:
            refusal = check_order(self.limits, self._intent(req), self._facts(req.symbol, now))
            if refusal is not None:
                self._refuse(refusal, now)
                raise refusal.error()

    def _intent(self, req: OrderRequest) -> OrderIntent:
        last = self._reference_price(req.symbol) or _ZERO
        ref = req.price or req.stop_price or last
        notional = (
            req.quote_order_qty
            if req.quote_order_qty is not None
            else (req.quantity or _ZERO) * ref
        )
        intent = OrderIntent(
            symbol=req.symbol,
            side=str(req.side),
            order_type=str(req.type),
            notional=notional,
            price=req.price or req.stop_price,
            prices=tuple(p for p in (req.price, req.stop_price) if p is not None),
            trailing=req.trailing_delta is not None,
        )
        return intent if self._futures is None else self._futures_intent(req, intent)

    def _futures_intent(self, req: OrderRequest, intent: OrderIntent) -> OrderIntent:
        """A futures order carries the leverage and the liquidation distance it leaves. A
        reduce-only order, or one that opens nothing, leaves no leverage to check."""
        futures = replace(intent, futures=True)
        ref = self._reference_price(req.symbol)
        if req.reduce_only or ref is None or self._futures is None:
            return futures
        marks = {s: p for s in self.config.symbols if (p := self._reference_price(s)) is not None}
        preview = self._futures.account(self.key).preview_open(req, ref, marks)
        if preview is None:
            return futures
        distance = _distance(preview, ref)
        return replace(futures, leverage=preview.leverage, liquidation_distance_pct=distance)

    def _facts(self, symbol: str, now: int) -> Facts:
        orders = self._orders_now()
        times = [o.time for o in orders]
        return Facts(
            now=now,
            symbols=self.config.symbols,
            budget=self.config.budget,
            position_value=self.position_value(symbol),
            orders_last_hour=self.orders_last_hour(now),
            last_order_time=max(times) if times else None,
            open_orders=len(self._open_orders_now()),
            last_price=self._reference_price(symbol),
            fresh=self._fresh(symbol),
        )

    def _refuse(self, refusal: Refusal, now: int) -> None:
        """Journal the refusal: in the open decision if there is one, else in its own row.
        Enough refusals in an hour pause the session."""
        entry = {
            "time": str(now),
            "limit": refusal.limit,
            "code": refusal.code,
            "message": refusal.message,
            "hint": refusal.hint,
        }
        kept = [t for t in self.state.recent_refusals if t > now - HOUR_MS]
        recent = (*kept, now)
        self.state = replace(self.state, recent_refusals=recent)
        self._event("refused", f"{refusal.limit}: {refusal.message}")
        if self.state.pending is None and self.state.thinking is None:
            self._decisions.append(
                DecisionRecord(
                    time=now,
                    trigger="manual",
                    action="hold",
                    reasoning=f"refused: {refusal.message}",
                    driver="system",
                    refusals=(entry,),
                )
            )
        else:
            self.state = replace(self.state, open_refusals=(*self.state.open_refusals, entry))
        if self.running and hits_pause(self.limits, len(recent)):
            self._pause(PauseReason.LIMIT_HITS, now, f"{len(recent)} refusals in an hour")
        self._save("refused")

    # Journal

    def log(self, data: DecisionInput, now: int) -> DecisionRecord:
        """Record a decision with the orders placed and cancelled since the last one, and the
        refusals and briefing it followed. The caller saves it under the lock."""
        state = self.state
        non_decision = data.action in NON_DECISIONS
        placed = tuple(
            o.order_id for o in self._account.state().orders if o.order_id >= state.decision_mark
        )
        briefing = state.briefing or {}
        record = DecisionRecord(
            time=now,
            trigger=_decision_trigger(state.thinking or state.pending),
            action=data.action,
            reasoning=data.reasoning,
            driver=self.config.driver,
            confidence=data.confidence,
            next_check=data.next_check,
            model=data.model,
            orders_placed=() if non_decision else placed,
            orders_cancelled=() if non_decision else state.cancelled,
            refusals=() if non_decision else state.open_refusals,
            tokens_in=data.tokens_in,
            tokens_out=data.tokens_out,
            briefing_hash=briefing.get("hash"),
            briefing_text=briefing.get("text"),
            latency_ms=data.latency_ms,
            model_calls=data.model_calls,
            tool_calls=data.tool_calls,
            children=() if non_decision else state.children,
        )
        if non_decision:
            self.state = replace(
                state,
                thinking=None,
                pending=None if data.action == "skipped" else state.pending,
                briefing=None,
            )
            self._event(data.action, data.reasoning[:100])
        else:
            self.state = replace(
                state,
                thinking=None,
                pending=state.pending if state.thinking is not None else None,
                unanswered=0,
                open_refusals=(),
                cancelled=(),
                children=(),
                briefing=None,
                decision_mark=self._account.state().next_order_id,
            )
            self._event("decision", f"{data.action}: {data.reasoning[:100]}")
        self._decisions.append(record)
        return record

    def note_briefing(self, text: str, digest: str, now: int) -> None:
        self.state = replace(self.state, briefing={"hash": digest, "text": text, "time": str(now)})

    def save(self, kind: str) -> None:
        self._save(kind)

    async def pause(self, reason: str, now: int, detail: str) -> bool:
        async with self._lock:
            if not self.running:
                return False
            self._busy = True
            try:
                self.pause_now(reason, now, detail)
            finally:
                self._busy = False
            return True

    # Status changes (the caller holds the lock)

    def pause_now(self, reason: str, now: int, detail: str) -> None:
        self._pause(reason, now, detail)
        self._save("pause")

    def _pause(self, reason: str, now: int, detail: str) -> None:
        if not self.running:
            return
        midnight = reason in (PauseReason.DAILY_LOSS, PauseReason.CAPS)
        resume_at = next_utc_midnight(now) if midnight else None
        self.state = replace(
            self.state, status=Status.PAUSED, pause_reason=reason, resume_at=resume_at
        )
        self._event("paused", f"paused ({reason}): {detail}")

    def _resume_state(self, now: int, detail: str) -> None:
        self.state = replace(self.state, status=Status.RUNNING, pause_reason=None, resume_at=None)
        self._event("resumed", f"resumed: {detail}")

    def resume_now(self, by: str, now: int) -> None:
        if self.state.status != Status.PAUSED:
            raise DomainError(
                ErrorInfo(
                    code="agent_not_paused",
                    message=f"{self.agent_id} is {self.state.status}, not paused.",
                    hint="only a paused session can be resumed",
                    location="action",
                )
            )
        reason = self.state.pause_reason or ""
        if not may_resume(reason, by):
            raise resume_refusal(reason, by)
        self._resume_state(now, f"by {by}")
        self._save("resume")

    async def resume(self, by: str, now: int) -> None:
        async with self._lock:
            self._busy = True
            try:
                self.resume_now(by, now)
            finally:
                self._busy = False

    async def set_limits(self, limits: Limits, by: str, now: int, detail: str) -> None:
        async with self._lock:
            self.config = replace(self.config, limits=limits)
            self._config_changed = True
            self._busy = True
            try:
                self._event("limits", f"limits changed by {by}: {detail}")
                if by == PERSON:
                    self._decisions.append(
                        DecisionRecord(
                            time=now,
                            trigger="manual",
                            action="adjust",
                            reasoning=f"limits loosened: {detail}",
                            driver=PERSON,
                        )
                    )
                self._save("limits")
            finally:
                self._busy = False

    async def set_allowed(self, allowed: Sequence[Allowed], by: str, now: int, detail: str) -> None:
        async with self._lock:
            self.config = replace(self.config, allowed=tuple(allowed))
            self._config_changed = True
            self._busy = True
            try:
                self._event("limits", f"strategies changed by {by}: {detail}")
                self._decisions.append(
                    DecisionRecord(
                        time=now,
                        trigger="manual",
                        action="adjust",
                        reasoning=f"strategies changed: {detail}",
                        driver=by,
                    )
                )
                self._save("limits")
            finally:
                self._busy = False

    async def decide(self, data: DecisionInput, now: int) -> DecisionRecord:
        async with self._lock:
            if self.state.status == Status.STOPPED or self.state.status == Status.FAILED:
                raise DomainError(
                    ErrorInfo(
                        code="agent_stopped",
                        message=f"{self.agent_id} is {self.state.status}; "
                        "no decision can be logged.",
                        hint="start a new session",
                        location="agent_id",
                    )
                )
            self._busy = True
            try:
                record = self.log(data, now)
                self._save("decision")
                return self._stored(record)
            finally:
                self._busy = False

    def _stored(self, record: DecisionRecord) -> DecisionRecord:
        """The record with the id the store gave it on insert (0 until saved). The caller holds the
        lock and has just saved it, so it is the newest journal row."""
        newest = self._env.store.decisions(self.agent_id, 1, 0)
        return replace(record, decision_id=newest[0].decision_id) if newest else record

    async def brief(self, text: str, digest: str, now: int) -> None:
        async with self._lock:
            self._busy = True
            try:
                self.note_briefing(text, digest, now)
                self._save("briefing")
            finally:
                self._busy = False

    async def stop(self, *, close: bool, reason: str, detail: str | None = None) -> bool:
        """Stop by request or by a risk stop. False if it had already stopped."""
        async with self._lock:
            if not self.live:
                return False
            self._busy = True
            try:
                await self._stop_locked(close, reason, detail or reason)
            finally:
                self._busy = False
            return True

    async def _stop_locked(self, close: bool, reason: str, detail: str) -> None:
        with self._env.hold():
            await self._env.stop_children(self.agent_id, close)
            if close:
                await self._cancel_open()
                await (self._sell_base() if self._futures is None else self._close_positions())
            await self._cancel_open()
            now = self._env.clock()
            self.state = replace(
                self.state,
                status=Status.STOPPED,
                ended=now,
                stop_reason=reason,
                pending=None,
                thinking=None,
            )
            self._event("stopped", detail)
            self._finish()
        self._env.live.detach(self.key)
        self._attached = False
        for symbol in self.config.symbols:
            await self._env.live.unwatch(symbol)
        self._env.on_finish(self)

    async def _cancel_open(self) -> None:
        for order in self._open_orders_now():
            if self._order_now(order.order_id).status in _OPEN:
                await self._cancel_order(order.order_id)

    async def _close_positions(self) -> None:
        """A futures session's close: each open leg is closed by a reduce-only market order."""
        if self._futures is None:
            return
        account = self._futures.account(self.key)
        one_way = account.position_mode is PositionMode.ONE_WAY
        for position in account.positions():
            req = closing_request(position, one_way, OrderSource.AGENT, self.agent_id)
            try:
                await self._futures.place(self.key, req)
                self._event("sell", f"market {req.side} {req.quantity} {position.symbol} (close)")
            except DomainError as exc:
                self._event("sell_failed", f"{exc.info.code}: {exc.info.message}")

    async def _sell_base(self) -> None:
        for symbol in self.config.symbols:
            info = self._env.info[symbol]
            qty = round_qty(self._wallet.balance(info.base_asset).free, info.lot_size)
            if qty <= _ZERO:
                continue
            waited = 0.0
            while self._env.live.latest_book(symbol) is None and waited < _BOOK_WAIT_S:
                await asyncio.sleep(_BOOK_POLL_S)
                waited += _BOOK_POLL_S
            req = OrderRequest(
                symbol=symbol,
                side=Side.SELL,
                type=OrderType.MARKET,
                quantity=qty,
                source=OrderSource.AGENT,
                source_id=self.agent_id,
            )
            try:
                await self._env.live.place_for(self.key, req)
                self._event("sell", f"market sell {qty} {info.base_asset}")
            except DomainError as exc:
                self._event("sell_failed", f"{exc.info.code}: {exc.info.message}")

    def _finish(self) -> None:
        """Return the funds to spot and save the final state, in one transaction."""
        change = self._build("stop")
        try:
            self._env.finish(self.agent_id, change)
        except Exception:
            self._reload()
            raise
        self._mark(change.state, _snapshot(self._wallet))

    # Saves

    def persist(self) -> None:
        """Called by the matcher after each change. Own fills and expiries wake the session.
        While this session is in the middle of an action, its wake is queued now and written
        with that action's save, in the same transaction."""
        if self._busy:
            self._own_events()
            return
        if not self._dirty():
            return
        self._busy = True
        try:
            self._own_events()
            self._save("stream")
        finally:
            self._busy = False

    def _own_events(self) -> None:
        now = self._env.clock()
        fills = self._fills_now()[self._persisted_fills :]
        own = [f for f in fills if f.symbol in self.config.symbols]
        if self._futures is not None:
            for fill in own:
                self._event("fill", f"{fill.side} {fill.qty} {fill.symbol} at {fill.price}")
        if own:
            self._wake("event", now)
        for order in self._account.state().orders:
            if (
                order.status is OrderStatus.EXPIRED
                and self._persisted_status.get(order.order_id) != order.status
            ):
                self._wake("event", now)

    def _dirty(self) -> bool:
        return bool(
            self._events
            or self._equity
            or self._decisions
            or self._config_changed
            or _snapshot(self._wallet) != self._persisted_wallet
            or len(self._fills_now()) != self._persisted_fills
            or self._changed_orders()
            or (
                self._futures is None
                and self._env.live.snapshot_of(self.key) != self._persisted_matcher
            )
        )

    def _changed_orders(self) -> list[Order]:
        return [
            order
            for order in self._account.state().orders
            if self._persisted_orders.get(order.order_id) != order
        ]

    def _event(self, kind: str, detail: str) -> None:
        now = self._env.clock()
        self._events.append(AccountEventRow(now, kind, detail))
        feed_kind = _EVENT_FEED.get(kind)
        if feed_kind is not None:
            self._feed.append(draft(feed_kind, now, self.key, detail))

    def _current(self, wallet: dict[str, tuple[Decimal, Decimal]]) -> AgentState:
        if self._futures is None and self._attached:
            matcher = self._env.live.snapshot_of(self.key)
        else:
            matcher = self.state.matcher
        return replace(self.state, wallet=wallet, account=self._account.state(), matcher=matcher)

    def _build(self, kind: str) -> AgentChange:
        now = self._env.clock()
        wallet = _snapshot(self._wallet)
        fills = self._fills_now()[self._persisted_fills :]
        changed = self._changed_orders()
        by_id = {f.order_id: self._order_now(f.order_id) for f in fills}
        feed = [
            *self._feed,
            *fill_drafts(now, fills, by_id, self.key),
            *status_drafts(now, self.key, dict(self._persisted_status), changed),
        ]
        state = self._current(wallet)
        self.state = state
        return AgentChange(
            agent_id=self.agent_id,
            state=state,
            orders=changed,
            fills=list(fills),
            equity=list(self._equity),
            events=list(self._events),
            ledger=self._ledger(kind, wallet, bool(fills), now),
            feed=feed,
            decisions=list(self._decisions),
            config=self.config if self._config_changed else None,
        )

    def _save(self, kind: str) -> None:
        self._commit(self._build(kind))

    def _commit(self, change: AgentChange) -> None:
        try:
            self._env.store.commit(change)
        except Exception:
            self._reload()
            raise
        self._mark(change.state, _snapshot(self._wallet))
        if self.config.driver in (DRIVER_BUILTIN, DRIVER_REBALANCE) and self.wake_ready():
            self._env.wakeup(self.agent_id)

    def wake_ready(self) -> bool:
        """A built-in wake waits: the session runs, a trigger is queued and no wake is thinking."""
        return self.running and self.state.pending is not None and self.state.thinking is None

    async def begin_wake(self) -> bool:
        """The built-in driver takes the queued triggers. The wake is thinking until its decision
        or its no-decision row is written. Triggers that come meanwhile form the next wake."""
        async with self._lock:
            if not self.wake_ready():
                return False
            self._busy = True
            try:
                self.state = replace(self.state, thinking=self.state.pending, pending=None)
                self._save("wake")
            finally:
                self._busy = False
            return True

    def rebalance_plan(self) -> Plan:
        """The rebalance orders for the holdings and prices now (no order is placed here)."""
        setup = self.setup
        if setup is None:
            raise DomainError(ErrorInfo(code="not_rebalance", message="not a rebalance session"))
        infos = {s: self._env.info[s] for s in setup.symbols}
        holdings = {s: self._wallet.balance(infos[s].base_asset).total for s in setup.symbols}
        prices = {s: self.state.prices[s] for s in setup.symbols}
        return plan_rebalance(
            setup.targets,
            holdings,
            prices,
            infos,
            self._wallet.balance(setup.quote).free,
            setup.threshold,
            self._env.fees[setup.symbols[0]].taker,
            force=all(qty == _ZERO for qty in holdings.values()),
        )

    async def rebalance_step(self, now: int) -> DecisionInput:
        """One wake of a bot.rebalance session: on a decision wake, place the IOC orders of the
        plan through the normal order path (limits, sub-wallet, journal); return the reason."""
        setup = self.setup
        if setup is None:
            raise DomainError(ErrorInfo(code="not_rebalance", message="not a rebalance session"))
        if "wake" not in (self.state.thinking or "").split("+"):
            return _rebalance_note(
                "hold", "event wake (own fill or alert): the next candle decides"
            )
        if not is_decision_wake(self.state.wakes - 1, setup.every):
            return _rebalance_note("hold", f"wake {self.state.wakes}: between decisions")
        plan = self.rebalance_plan()
        if not plan.triggered:
            return _rebalance_note("hold", plan.reason)
        placed = 0
        refused: list[str] = []
        for order in plan.orders:
            try:
                await self.place(ioc_request(order), now)
                placed += 1
            except DomainError as exc:
                refused.append(f"{order.symbol} {order.side}: {exc.info.code}")
        reason = f"{plan.reason}; {placed} of {len(plan.orders)} IOC orders placed"
        if refused:
            reason += "; refused " + ", ".join(refused)
        return _rebalance_note("adjust" if placed else "hold", reason)

    async def close_wake(self, data: DecisionInput, now: int) -> DecisionRecord:
        """Journal a wake that ends without a decision (a model failure, a timeout, a skipped
        wake): nothing it did is lost, and the orders stay for the next decision."""
        async with self._lock:
            self._busy = True
            try:
                record = self.log(data, now)
                self._save("decision")
                return self._stored(record)
            finally:
                self._busy = False

    async def interrupted(self, now: int) -> None:
        """Recovery: a wake that was thinking when the app stopped is journaled once."""
        if self.state.thinking is None:
            return
        data = DecisionInput(
            action="no_decision",
            reasoning="interrupted: the app stopped while the wake was thinking",
            confidence=None,
            next_check=None,
            model=None,
            tokens_in=None,
            tokens_out=None,
        )
        async with self._lock:
            self._busy = True
            try:
                self.log(data, now)
                self._save("recover")
            finally:
                self._busy = False

    def _ledger(
        self, kind: str, wallet: dict[str, tuple[Decimal, Decimal]], traded: bool, now: int
    ) -> list[LedgerRow]:
        row_kind = "trade" if traded else kind
        rows: list[LedgerRow] = []
        for asset in sorted(set(self._persisted_wallet) | set(wallet)):
            old_free, old_locked = self._persisted_wallet.get(asset, (_ZERO, _ZERO))
            new_free, new_locked = wallet.get(asset, (_ZERO, _ZERO))
            if new_free == old_free and new_locked == old_locked:
                continue
            delta = (new_free - old_free, new_locked - old_locked)
            rows.append(LedgerRow(now, self.key, row_kind, asset, delta[0], delta[1]))
        return rows

    def _mark(self, state: AgentState, wallet: dict[str, tuple[Decimal, Decimal]]) -> None:
        self.state = state
        self._persisted_orders = _copies(state.account.orders)
        self._persisted_status = {o.order_id: o.status for o in state.account.orders}
        self._persisted_fills = self._saved_fill_count(state)
        self._persisted_wallet = wallet
        self._persisted_matcher = state.matcher
        self._events = []
        self._feed = []
        self._equity = []
        self._decisions = []
        self._config_changed = False

    def _reload(self) -> None:
        record = self._env.store.load(self.agent_id)
        if record is None:
            raise RuntimeError(f"agent {self.agent_id} is missing from the store")
        self.config = record.config
        self._wallet.restore(
            {asset: free for asset, (free, _) in record.state.wallet.items()},
            {asset: locked for asset, (_, locked) in record.state.wallet.items()},
        )
        self._account.restore(record.state.account)
        if self._futures is None:
            self._env.live.restore_of(self.key, record.state.matcher)
        self._mark(record.state, _snapshot(self._wallet))


def _distance(preview: FuturesPreview, mark: Decimal) -> Decimal | None:
    """The liquidation distance of a preview, in percent of the mark (None when it has none)."""
    if preview.liquidation_price is None:
        return None
    return liquidation_distance_pct(preview.liquidation_price, mark)


def _rebalance_note(action: str, reason: str) -> DecisionInput:
    return DecisionInput(
        action=action,
        reasoning=reason[:500],
        confidence=None,
        next_check=None,
        model=None,
        tokens_in=None,
        tokens_out=None,
    )


def _levels(config: AgentConfig, symbol: str) -> RiskStops:
    return RiskStops(
        stop_below=config.stop_below.get(symbol), stop_above=config.stop_above.get(symbol)
    )


def _profit(take_profit_pct: Decimal) -> RiskStops:
    return RiskStops(take_profit_pct=take_profit_pct)
