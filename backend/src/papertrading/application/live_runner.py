"""One live run (F16): its sub-wallet, its account on the shared matcher and its strategy session.

Closed candles come from the candle poller. Stream events reach the run through its matcher, so
fills between candles are saved as they happen. Each processed candle is one store transaction
that also moves `last_candle`. A failed save reloads the run from the store and drops the
strategy session, so the candle is processed again, with the strategy rebuilt from history, on
the next poll.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from decimal import Decimal

from papertrading.application.agent_run import FuturesPort
from papertrading.application.futures_requests import closing_request
from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.ports import (
    TIMEFRAME_MS,
    AccountEventRow,
    ClosedCandleSource,
    LedgerRow,
    LiveChange,
    LiveRunRecord,
    LiveRunState,
    LiveRunStore,
    SandboxPort,
    SandboxSession,
)
from papertrading.application.recovery import plan_candles
from papertrading.application.run_backtest import WARMUP_CANDLES
from papertrading.domain.engine.step import (
    EquityPoint,
    FuturesView,
    PortfolioView,
    list_legs,
    to_request,
)
from papertrading.domain.errors import (
    DomainError,
    ErrorInfo,
    shape_error,
    unknown_symbol_error,
)
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import PositionMode
from papertrading.domain.exchange.rules import round_qty
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.live.events import (
    EventKind,
    FeedDraft,
    draft,
    fill_drafts,
    status_drafts,
)
from papertrading.domain.live.risk import equity_hit
from papertrading.domain.models import (
    Candle,
    Order,
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
)

_ZERO = Decimal("0")
_OPEN = (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED)
_BOOK_WAIT_S = 8.0
_BOOK_POLL_S = 0.1
_NOT_ENOUGH_HISTORY = "not_enough_history"
# The run's own events that reach the feed, by their event name in the run's account events.
_FEED_KINDS: dict[str, EventKind] = {
    "gap": EventKind.GAP,
    "risk_stop": EventKind.RISK_STOP,
    "failed": EventKind.RUN_FAILED,
    "stopped": EventKind.RUN_STOPPED,
}


@dataclass(frozen=True, slots=True)
class RunEnv:
    store: LiveRunStore
    sandbox: SandboxPort
    source: ClosedCandleSource
    live: LiveMatchingService
    clock: Callable[[], int]
    info: SymbolInfo
    symbols: Mapping[str, SymbolInfo]
    fees: Mapping[str, FeeSchedule]
    finish: Callable[[str, LiveChange], dict[str, Decimal]]
    hold: Callable[[], AbstractContextManager[None]]
    on_finish: Callable[["LiveRun"], None]


def _wallet_of(state: LiveRunState) -> Wallet:
    wallet = Wallet()
    wallet.restore(
        {asset: free for asset, (free, _) in state.wallet.items()},
        {asset: locked for asset, (_, locked) in state.wallet.items()},
    )
    return wallet


WalletSnapshot = dict[str, tuple[Decimal, Decimal]]


def _snapshot(wallet: Wallet) -> WalletSnapshot:
    return {b.asset: (b.free, b.locked) for b in wallet.balances()}


def _copies(orders: Sequence[Order]) -> dict[int, Order]:
    """Copies of the orders as saved. The account changes its order objects in place, so the
    saved snapshot must not share them."""
    return {o.order_id: replace(o) for o in orders}


def _order_id(raw: object) -> int:
    try:
        return int(str(raw))
    except ValueError:
        raise shape_error("cancel", f"cancel must be an order id, got {raw!r}") from None


def _mapping(raw: object, key: str) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        raise shape_error(key, f"{key} must be an intent mapping")
    return raw  # pyright: ignore[reportUnknownVariableType]


async def open_session(
    env: RunEnv,
    code: str,
    params: Mapping[str, object],
    seed: int,
    timeframe: str,
    before: int,
) -> SandboxSession:
    """Open a strategy session warmed up on the closed candles before `before`."""
    step = TIMEFRAME_MS[timeframe]
    history = await env.source.fetch_candles(
        env.info.symbol, timeframe, before - WARMUP_CANDLES * step, before
    )
    session = await env.sandbox.open(code, params, env.info, seed, history, {})
    if session.warmup > 0:
        await session.close()
        raise DomainError(
            ErrorInfo(
                code=_NOT_ENOUGH_HISTORY,
                message="The strategy needs more candles before the run starts.",
                hint=f"it needs {session.warmup} more closed candles of history",
                location="strategy",
            )
        )
    return session


class LiveRun:
    def __init__(
        self,
        env: RunEnv,
        record: LiveRunRecord,
        wallet: Wallet,
        session: SandboxSession | None,
        futures: FuturesPort | None = None,
    ) -> None:
        self._env = env
        self.config = record.config
        self.state: LiveRunState = record.state
        self._wallet = wallet
        self._account = Account(wallet, env.symbols, env.fees, owner_id=record.config.run_id)
        self._account.restore(record.state.account)
        self._session = session
        self._futures = futures
        self._lock = asyncio.Lock()
        self._busy = False
        self._events: list[AccountEventRow] = []
        self._feed: list[FeedDraft] = []
        self._equity: list[EquityPoint] = []
        self._rejected: list[ErrorInfo] = []
        self._view_fills = len(record.state.account.fills)
        if futures is not None:
            self._view_fills = len(futures.account(record.config.run_id).fills())
        self._persisted_orders = _copies(record.state.account.orders)
        self._persisted_fills = len(record.state.account.fills)
        self._persisted_wallet = _snapshot(wallet)
        self._persisted_matcher = record.state.matcher
        self._attached = False

    @property
    def run_id(self) -> str:
        return self.config.run_id

    @property
    def account(self) -> Account:
        return self._account

    @property
    def wallet(self) -> Wallet:
        return self._wallet

    @property
    def running(self) -> bool:
        return self.state.status == "running"

    @property
    def last_candle(self) -> int | None:
        return self.state.last_candle

    def attach(self) -> None:
        """Put the run's account on the shared matcher, with the matcher state it was saved with.
        A futures run is attached to its futures account instead."""
        if self._futures is not None:
            self._futures.attach(self.run_id)
            self._attached = True
            return
        self._env.live.attach(self.run_id, self._account, self.persist)
        self._env.live.restore_of(self.run_id, self.state.matcher)
        self._attached = True

    def start_change(self) -> tuple[LiveChange, LiveRunState, WalletSnapshot]:
        """The save that marks a new run running, written in the same transaction as its
        reservation. The reserve ledger rows are already in that transaction, so none here."""
        wallet = _snapshot(self._wallet)
        state = self._current_state(wallet)
        now = self._env.clock()
        started = draft(
            EventKind.RUN_STARTED,
            now,
            self.run_id,
            f"{self.config.label} started on {self.config.symbol} {self.config.timeframe}",
        )
        change = LiveChange(self.run_id, state, [], [], [], [], [], [started])
        return change, state, wallet

    def mark_started(self, state: LiveRunState, wallet: WalletSnapshot) -> None:
        self._mark_saved(state, wallet)

    async def on_candles(self, candles: list[Candle], now: int) -> None:
        """Process the closed candles after last_candle: normally, or replayed after a gap."""
        async with self._lock:
            if not self.running:
                return
            plan = plan_candles(self.state.last_candle, candles)
            if plan is None:
                return
            self._busy = True
            try:
                if plan.gap is not None:
                    await self._reopen(plan.candles[0].t)
                    gap = plan.gap
                    self._event(
                        "gap",
                        f"from {gap.from_candle} to {gap.to_candle}: {gap.candles} candles "
                        "replayed without orders",
                    )
                for candle in plan.candles:
                    if not self.running:
                        break
                    await self._step(candle, replay=plan.replay)
            finally:
                self._busy = False

    async def stop(self, *, sell: bool, reason: str, kind: str, detail: str | None = None) -> bool:
        """Stop the run by request or by a risk stop. False if it had already stopped."""
        async with self._lock:
            if not self.running:
                return False
            self._busy = True
            try:
                await self._stop_locked(
                    sell=sell, status="stopped", reason=reason, kind=kind, detail=detail
                )
            finally:
                self._busy = False
            return True

    def liquidated(self) -> bool:
        """F26: a futures bot run stops at its first liquidation of its account."""
        if self._futures is None or not self.config.stop_on_liquidation:
            return False
        return len(self._futures.account(self.run_id).liquidations) > 0

    def persist(self) -> None:
        """Save what the matcher changed between candles (fills, cancels). Skipped while a candle
        is being processed, because that candle's save includes these changes."""
        if self._busy or not self._dirty():
            return
        self._save("stream")

    async def _step(self, candle: Candle, replay: bool) -> None:
        if self._session is None:
            await self._reopen(candle.t)
        session = self._session
        if session is None:
            raise RuntimeError("no strategy session")
        view = self._view(candle)
        try:
            intents, _ = await session.step(candle, view)
        except DomainError as exc:
            await self._fail(exc.info)
            return
        except Exception as exc:
            await self._fail(
                ErrorInfo(
                    code="internal_error",
                    message=f"{type(exc).__name__}: {exc}",
                    hint="the server log has the traceback",
                )
            )
            return
        try:
            if not replay:
                await self._apply(intents)
            equity = self._equity_at(candle.c)
            self._equity.append(EquityPoint(candle.t, equity))
            self.state = replace(
                self.state, last_candle=candle.t, processed=self.state.processed + 1
            )
            self._save("candle")
        except Exception:
            await self._drop_session()
            raise
        hit = equity_hit(self.config.stops, self.config.start_value, equity)
        if hit is not None and self.running:
            await self._stop_locked(
                sell=True,
                status="stopped",
                reason=f"risk_stop:{hit.reason}",
                kind="risk_stop",
                detail=hit.detail,
            )
        elif self.running and self.liquidated():
            await self._stop_locked(
                sell=False,
                status="stopped",
                reason="liquidation",
                kind="liquidation",
                detail="the position was liquidated; the bot stops",
            )

    def _view(self, candle: Candle) -> PortfolioView:
        if self._futures is not None:
            return self._futures_view(candle)
        info = self._env.info
        quote = self._wallet.balance(info.quote_asset)
        base = self._wallet.balance(info.base_asset)
        fills = self._account.fills()
        new_fills = fills[self._view_fills :]
        self._view_fills = len(fills)
        rejected = self._rejected
        self._rejected = []
        return PortfolioView(
            time=candle.t,
            quote_free=quote.free,
            base_total=base.total,
            base_free=base.free,
            equity=quote.total + base.total * Decimal(str(candle.c)),
            open_orders=self._account.open_orders(info.symbol),
            new_fills=list(new_fills),
            rejected=rejected,
        )

    def _futures_view(self, candle: Candle) -> PortfolioView:
        """A futures run's view: the net size of its symbol is ctx.position, its legs and P&L come
        from its futures account, valued at the latest mark the account has seen (the candle's
        close only until the first mark tick arrives)."""
        futures = self._futures
        if futures is None:
            raise RuntimeError("the run is not a futures run")
        account = futures.account(self.run_id)
        symbol = self._env.info.symbol
        mark = account.marks().get(symbol, Decimal(str(candle.c)))
        fills = account.fills()
        new_fills = fills[self._view_fills :]
        self._view_fills = len(fills)
        rejected = self._rejected
        self._rejected = []
        net = account.net_size(symbol)
        return PortfolioView(
            time=candle.t,
            quote_free=account.wallet.balance(account.quote_asset).free,
            base_total=net,
            base_free=net,
            equity=account.equity({symbol: mark}),
            open_orders=account.open_orders(symbol),
            new_fills=list(new_fills),
            rejected=rejected,
            futures=FuturesView(account.views(symbol, mark), Decimal(0), []),
        )

    def _equity_at(self, price: float) -> Decimal:
        if self._futures is not None:
            symbol = self._env.info.symbol
            return self._futures.account(self.run_id).equity({symbol: Decimal(str(price))})
        info = self._env.info
        quote = self._wallet.balance(info.quote_asset).total
        base = self._wallet.balance(info.base_asset).total
        return quote + base * Decimal(str(price))

    async def _apply(self, intents: Sequence[Mapping[str, object]]) -> None:
        for intent in intents:
            try:
                await self._apply_one(intent)
            except DomainError as exc:
                self._rejected.append(exc.info)
                self._event("rejected", f"{exc.info.code}: {exc.info.message}")

    async def _apply_one(self, intent: Mapping[str, object]) -> None:
        live = self._env.live
        symbol = self._env.info.symbol
        if "cancel" in intent:
            order_id = _order_id(intent["cancel"])
            self._order_of(order_id)
            await self._cancel(order_id)
            return
        if "oco" in intent:
            if self._futures is not None:
                raise shape_error("oco", "OCO orders are not available for futures yet (F26)")
            pair = _mapping(intent["oco"], "oco")
            if "above" not in pair or "below" not in pair:
                raise shape_error("oco", "oco needs an 'above' and a 'below' intent")
            above = self._tag(to_request(_mapping(pair["above"], "above"), symbol))
            below = self._tag(to_request(_mapping(pair["below"], "below"), symbol))
            self._check_symbol(above)
            self._check_symbol(below)
            await live.place_oco_for(self.run_id, above, below)
            return
        for kind in ("oto", "otoco"):
            if kind in intent:
                await self._place_list(kind, intent[kind], symbol)
                return
        req = self._tag(to_request(intent, symbol))
        self._check_symbol(req)
        await self._place(req)

    async def _place_list(self, kind: str, body: object, symbol: str) -> None:
        if self._futures is not None:
            raise shape_error(kind, "OTO and OTOCO lists are not available for futures")
        working, pending = list_legs(kind, body, symbol)
        working = self._tag(working)
        legs = tuple(self._tag(p) for p in pending)
        for req in (working, *legs):
            self._check_symbol(req)
        await self._env.live.place_list_for(self.run_id, working, legs)

    async def _place(self, req: OrderRequest) -> None:
        if self._futures is not None:
            await self._futures.place(self.run_id, req)
            return
        await self._env.live.place_for(self.run_id, req)

    async def _cancel(self, order_id: int) -> None:
        if self._futures is not None:
            await self._futures.cancel(self.run_id, order_id)
            return
        await self._env.live.cancel_for(self.run_id, order_id)

    def _order_of(self, order_id: int) -> Order:
        if self._futures is not None:
            return self._futures.account(self.run_id).order(order_id)
        return self._account.order(order_id)

    def _tag(self, req: OrderRequest) -> OrderRequest:
        return replace(req, source=OrderSource.STRATEGY, source_id=self.run_id)

    def _check_symbol(self, req: OrderRequest) -> None:
        if req.symbol != self._env.info.symbol:
            raise unknown_symbol_error(req.symbol)

    async def _fail(self, info: ErrorInfo) -> None:
        line = info.details.get("line")
        where = "" if line is None else f" at line {line}"
        detail = f"{info.code}{where}: {info.message} {info.hint}".strip()
        await self._stop_locked(
            sell=False,
            status="failed",
            reason=info.code,
            kind="failed",
            detail=detail,
            error=info,
        )

    async def _stop_locked(
        self,
        *,
        sell: bool,
        status: str,
        reason: str,
        kind: str,
        detail: str | None = None,
        error: ErrorInfo | None = None,
    ) -> None:
        with self._env.hold():
            if sell:
                await self._cancel_open()
                await self._sell_base()
            await self._cancel_open()
            now = self._env.clock()
            self.state = replace(
                self.state, status=status, ended=now, stop_reason=reason, error=error
            )
            self._event(kind, detail or reason)
            self._finish("stop")
        await self._close()

    async def _cancel_open(self) -> None:
        for order in self._open_orders():
            if self._order_of(order.order_id).status in _OPEN:
                await self._cancel(order.order_id)

    def _open_orders(self) -> list[Order]:
        if self._futures is not None:
            return self._futures.account(self.run_id).open_orders(self._env.info.symbol)
        return self._account.open_orders()

    async def _close_positions(self) -> None:
        """A futures run's close: its open leg is closed by a reduce-only market order."""
        futures = self._futures
        if futures is None:
            return
        account = futures.account(self.run_id)
        one_way = account.position_mode is PositionMode.ONE_WAY
        for position in account.positions(self._env.info.symbol):
            req = closing_request(position, one_way, OrderSource.STRATEGY, self.run_id)
            try:
                await futures.place(self.run_id, req)
                self._event("sell", f"market {req.side} {req.quantity} {position.symbol} (close)")
            except DomainError as exc:
                self._event("sell_failed", f"{exc.info.code}: {exc.info.message}")

    async def _sell_base(self) -> None:
        if self._futures is not None:
            await self._close_positions()
            return
        info = self._env.info
        qty = round_qty(self._wallet.balance(info.base_asset).free, info.lot_size)
        if qty <= _ZERO:
            return
        waited = 0.0
        while self._env.live.latest_book(info.symbol) is None and waited < _BOOK_WAIT_S:
            await asyncio.sleep(_BOOK_POLL_S)
            waited += _BOOK_POLL_S
        req = OrderRequest(
            symbol=info.symbol,
            side=Side.SELL,
            type=OrderType.MARKET,
            quantity=qty,
            source=OrderSource.STRATEGY,
            source_id=self.run_id,
        )
        try:
            await self._env.live.place_for(self.run_id, req)
            self._event("sell", f"market sell {qty} {info.base_asset}")
        except DomainError as exc:
            self._event("sell_failed", f"{exc.info.code}: {exc.info.message}")

    async def _close(self) -> None:
        if self._futures is None:
            self._env.live.detach(self.run_id)
        self._attached = False
        await self._env.live.unwatch(self._env.info.symbol)
        await self._drop_session()
        self._env.on_finish(self)

    async def _drop_session(self) -> None:
        session = self._session
        self._session = None
        if session is not None:
            await session.close()

    async def _reopen(self, before: int) -> None:
        await self._drop_session()
        self._session = await open_session(
            self._env,
            self.config.code,
            self.config.params,
            self.config.seed,
            self.config.timeframe,
            before,
        )

    def _event(self, kind: str, detail: str) -> None:
        now = self._env.clock()
        self._events.append(AccountEventRow(now, kind, detail))
        feed_kind = _FEED_KINDS.get(kind)
        if feed_kind is not None:
            self._feed.append(draft(feed_kind, now, self.run_id, detail))

    def _dirty(self) -> bool:
        return bool(
            self._events
            or self._equity
            or _snapshot(self._wallet) != self._persisted_wallet
            or len(self._account.fills()) != self._persisted_fills
            or self._changed_orders()
            or self._env.live.snapshot_of(self.run_id) != self._persisted_matcher
        )

    def _changed_orders(self) -> list[Order]:
        return [
            order
            for order in self._account.state().orders
            if self._persisted_orders.get(order.order_id) != order
        ]

    def _build(self, kind: str) -> tuple[LiveChange, LiveRunState, WalletSnapshot]:
        now = self._env.clock()
        wallet = _snapshot(self._wallet)
        fills = self._account.fills()[self._persisted_fills :]
        state = self._current_state(wallet)
        changed = self._changed_orders()
        before = {oid: order.status for oid, order in self._persisted_orders.items()}
        by_id = {f.order_id: self._account.order(f.order_id) for f in fills}
        feed = [
            *self._feed,
            *fill_drafts(now, fills, by_id, self.run_id),
            *status_drafts(now, self.run_id, before, changed),
        ]
        change = LiveChange(
            run_id=self.run_id,
            state=state,
            orders=changed,
            fills=list(fills),
            equity=list(self._equity),
            events=list(self._events),
            ledger=self._ledger(kind, wallet, bool(fills), now),
            feed=feed,
        )
        return change, state, wallet

    def _save(self, kind: str) -> None:
        change, state, wallet = self._build(kind)
        try:
            self._env.store.commit(change)
        except Exception:
            self._reload()
            raise
        self._mark_saved(state, wallet)

    def _finish(self, kind: str) -> None:
        """Release the funds and save the final state in one transaction. If that fails nothing
        changed: the run reloads and stays running, so the next check stops it again."""
        change, state, wallet = self._build(kind)
        try:
            self._env.finish(self.run_id, change)
        except Exception:
            self._reload()
            raise
        self._mark_saved(state, wallet)

    def _current_state(self, wallet: dict[str, tuple[Decimal, Decimal]]) -> LiveRunState:
        if self._futures is None and self._attached:
            matcher = self._env.live.snapshot_of(self.run_id)
        else:
            matcher = self.state.matcher
        return replace(
            self.state,
            wallet=wallet,
            account=self._account.state(),
            matcher=matcher,
        )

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
            rows.append(
                LedgerRow(
                    now,
                    f"live:{self.run_id}",
                    row_kind,
                    asset,
                    new_free - old_free,
                    new_locked - old_locked,
                )
            )
        return rows

    def _mark_saved(self, state: LiveRunState, wallet: dict[str, tuple[Decimal, Decimal]]) -> None:
        self.state = state
        self._persisted_orders = _copies(state.account.orders)
        self._persisted_fills = len(state.account.fills)
        self._persisted_wallet = wallet
        self._persisted_matcher = state.matcher
        self._events = []
        self._feed = []
        self._equity = []

    def _reload(self) -> None:
        record = self._env.store.load(self.run_id)
        if record is None:
            raise RuntimeError(f"run {self.run_id} is missing from the store")
        self.state = record.state
        self._wallet.restore(
            {asset: free for asset, (free, _) in record.state.wallet.items()},
            {asset: locked for asset, (_, locked) in record.state.wallet.items()},
        )
        self._account.restore(record.state.account)
        self._env.live.restore_of(self.run_id, record.state.matcher)
        self._mark_saved(record.state, _snapshot(self._wallet))
        self._view_fills = len(record.state.account.fills)
        self._rejected = []
