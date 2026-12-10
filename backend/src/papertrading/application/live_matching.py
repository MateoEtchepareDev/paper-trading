"""Live matching service: feeds the book matchers from one market stream.

The paper account has one matcher; each live run has its own (F16). Every book and trade event
goes to all of them, in a fixed order: the paper account, then the runs in the order they were
attached, so replays stay deterministic.

Callers must not busy-poll the service or the stream. A tight asyncio.sleep(0.01)
loop starved the ccxt.pro socket on Windows; poll at >= 0.1 s or await events.
"""

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from papertrading.application.ports import (
    MarketStream,
    MarkUpdate,
    StreamEvent,
    StreamState,
    StreamStatus,
)
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import (
    BookMatcher,
    BookSettings,
    MatcherState,
    MatchingAccount,
)
from papertrading.domain.exchange.events import Event
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Fill, Order, OrderRequest

_TICK_S = 0.25
_BOOK_WAIT_S = 8.0
_BOOK_POLL_S = 0.1
BNB_REFRESH_MS = 30_000
logger = logging.getLogger("papertrading.live")


def _wall_clock_ms() -> int:
    return int(time.time() * 1000)


@dataclass(slots=True)
class _Attached:
    account: MatchingAccount
    matcher: BookMatcher
    on_change: Callable[[], None] | None


class LiveMatchingService:
    def __init__(
        self,
        stream: MarketStream,
        account: Account,
        symbols: Mapping[str, SymbolInfo],
        settings: BookSettings | None = None,
        clock: Callable[[], int] = _wall_clock_ms,
        on_change: Callable[[], None] | None = None,
        on_stream: Callable[[StreamStatus], None] | None = None,
        bnb_price: Callable[[], Awaitable[Decimal | None]] | None = None,
    ) -> None:
        self._stream = stream
        self._account = account
        self._bnb_source = bnb_price
        self._bnb_value: Decimal | None = None
        self._bnb_at: int | None = None
        self._settings = settings or BookSettings()
        self._symbols: dict[str, SymbolInfo] = dict(symbols)
        self._matcher = BookMatcher(account, self._settings, self._symbols)
        self._clock = clock
        self._on_change = on_change
        self._on_stream = on_stream
        self._trade_hooks: list[Callable[[PublicTrade], None]] = []
        self._stream_state: dict[str, StreamState] = {}
        self._stale_reported: set[str] = set()
        self._runs: dict[str, _Attached] = {}
        self._subscribed: set[str] = set()
        self._watchers: dict[str, int] = {}
        self._seen: dict[str, int] = {}
        self._trades: dict[str, deque[PublicTrade]] = {}
        self._reconnecting: set[str] = set()
        self._run_task: asyncio.Task[None] | None = None

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        """Called after every change that may need saving; it raises if the save fails."""
        self._on_change = callback

    def add_on_trade(self, callback: Callable[[PublicTrade], None]) -> None:
        """Called for each public trade after the matchers have seen it, in the order added.
        Must not await."""
        self._trade_hooks.append(callback)

    def attach(
        self, key: str, account: MatchingAccount, on_change: Callable[[], None] | None = None
    ) -> None:
        """Give an account its own matcher on this stream. Events reach it after the paper one."""
        if key in self._runs:
            raise RuntimeError(f"account {key} is already attached")
        matcher = BookMatcher(account, self._settings, self._symbols)
        account.set_bnb_price(self._bnb_value)
        self._runs[key] = _Attached(account, matcher, on_change)

    def detach(self, key: str) -> None:
        self._runs.pop(key, None)

    def attached(self) -> list[str]:
        return list(self._runs)

    def snapshot_of(self, key: str) -> MatcherState:
        return self._runs[key].matcher.snapshot()

    def restore_of(self, key: str, state: MatcherState) -> None:
        self._runs[key].matcher.restore(state, self._clock())

    async def place(self, req: OrderRequest) -> Order:
        await self._ensure(req.symbol)
        try:
            order = self._matcher.place(req, self._clock())
            self._changed()
            return order
        finally:
            await self._release_if_idle(req.symbol)

    async def place_for(self, key: str, req: OrderRequest) -> Order:
        attached = self._runs[key]
        await self._ensure(req.symbol)
        try:
            order = attached.matcher.place(req, self._clock())
            self._changed()
            return order
        finally:
            await self._release_if_idle(req.symbol)

    async def place_oco(self, above: OrderRequest, below: OrderRequest) -> tuple[Order, Order]:
        await self._ensure(above.symbol)
        try:
            legs = self._matcher.place_oco(above, below, self._clock())
            self._changed()
            return legs
        finally:
            await self._release_if_idle(above.symbol)

    async def place_oco_for(
        self, key: str, above: OrderRequest, below: OrderRequest
    ) -> tuple[Order, Order]:
        attached = self._runs[key]
        await self._ensure(above.symbol)
        try:
            legs = attached.matcher.place_oco(above, below, self._clock())
            self._changed()
            return legs
        finally:
            await self._release_if_idle(above.symbol)

    async def place_list(
        self, working: OrderRequest, pending: Sequence[OrderRequest]
    ) -> tuple[Order, ...]:
        await self._ensure(working.symbol)
        try:
            legs = self._matcher.place_list(working, pending, self._clock())
            self._changed()
            return legs
        finally:
            await self._release_if_idle(working.symbol)

    async def place_list_for(
        self, key: str, working: OrderRequest, pending: Sequence[OrderRequest]
    ) -> tuple[Order, ...]:
        attached = self._runs[key]
        await self._ensure(working.symbol)
        try:
            legs = attached.matcher.place_list(working, pending, self._clock())
            self._changed()
            return legs
        finally:
            await self._release_if_idle(working.symbol)

    async def cancel(self, order_id: int) -> Order:
        order = self._matcher.cancel(order_id, self._clock())
        self._changed()
        await self._release_if_idle(order.symbol)
        return order

    async def cancel_for(self, key: str, order_id: int) -> Order:
        order = self._runs[key].matcher.cancel(order_id, self._clock())
        self._changed()
        await self._release_if_idle(order.symbol)
        return order

    def restore(self, state: MatcherState) -> None:
        self._matcher.restore(state, self._clock())

    def snapshot(self) -> MatcherState:
        return self._matcher.snapshot()

    def recent_trades(self, symbol: str) -> list[PublicTrade]:
        """The last public trades seen on the stream for `symbol` (at most 5)."""
        return list(self._trades.get(symbol, ()))

    def triggered_ids(self) -> frozenset[int]:
        return self._matcher.triggered_ids()

    def last_price(self, symbol: str) -> Decimal | None:
        return self._matcher.last_price(symbol)

    async def resume(self) -> None:
        """Subscribe to every symbol with an open order, so matching carries on after a restart."""
        symbols = {o.symbol for o in self._account.open_orders()}
        for attached in self._runs.values():
            symbols |= {o.symbol for o in attached.account.open_orders()}
        for symbol in sorted(symbols):
            await self._ensure(symbol)

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()
        for attached in list(self._runs.values()):
            if attached.on_change is not None:
                attached.on_change()

    def open_orders(self, symbol: str | None = None) -> list[Order]:
        return self._account.open_orders(symbol)

    def fills(self) -> list[Fill]:
        return self._account.fills()

    def drain_events(self) -> list[Event]:
        return self._matcher.drain_events()

    def latest_book(self, symbol: str) -> OrderBook | None:
        return self._matcher.book(symbol)

    def status(self, symbol: str) -> StreamStatus:
        now = self._clock()
        if symbol not in self._subscribed:
            state = StreamState.UNSUBSCRIBED
        elif symbol in self._reconnecting:
            state = StreamState.RECONNECTING
        else:
            last = self._seen.get(symbol)
            fresh = last is not None and now - last <= self._settings.stale_ms
            state = StreamState.LIVE if fresh else StreamState.STALE
        return StreamStatus(symbol, state, now)

    async def watch(self, symbol: str) -> None:
        self._watchers[symbol] = self._watchers.get(symbol, 0) + 1
        await self._ensure(symbol)

    async def wait_for_book(self, symbol: str, wait_s: float = _BOOK_WAIT_S) -> OrderBook | None:
        """The first book of `symbol` the stream delivers, or None after `wait_s` seconds. The
        caller must watch the symbol first, so the stream is subscribed while it waits."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        book = self.latest_book(symbol)
        while book is None and loop.time() < deadline:
            await asyncio.sleep(_BOOK_POLL_S)
            book = self.latest_book(symbol)
        return book

    async def wait_for_fresh_book(
        self, symbol: str, since: int, wait_s: float = _BOOK_WAIT_S
    ) -> OrderBook | None:
        """The latest book of `symbol` once the stream has delivered an event at or after `since`
        (local receipt time, not the exchange's clock), or None after `wait_s` seconds. A book kept
        from an earlier subscription does not count until the stream speaks again."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s

        def fresh() -> bool:
            seen = self._seen.get(symbol)
            return seen is not None and seen >= since and self.latest_book(symbol) is not None

        while not fresh() and loop.time() < deadline:
            await asyncio.sleep(_BOOK_POLL_S)
        return self.latest_book(symbol) if fresh() else None

    async def unwatch(self, symbol: str) -> None:
        remaining = self._watchers.get(symbol, 0) - 1
        if remaining > 0:
            self._watchers[symbol] = remaining
        else:
            self._watchers.pop(symbol, None)
        await self._release_if_idle(symbol)

    def set_bnb_price(self, price: Decimal | None) -> None:
        """The BNBUSDT price the accounts use for BNB fees (F26). None: fees go in the asset."""
        self._bnb_value = price
        self._account.set_bnb_price(price)
        for attached in self._runs.values():
            attached.account.set_bnb_price(price)

    async def refresh_bnb_price(self) -> None:
        """Read BNBUSDT from the ticker port now. A failed read clears the price, so no fee is
        taken in BNB on a stale or unknown price."""
        try:
            price = None if self._bnb_source is None else await self._bnb_source()
        except Exception:
            logger.exception("the BNBUSDT price could not be read; fees go in the received asset")
            price = None
        self._bnb_at = self._clock()
        self.set_bnb_price(price)

    def on_mark(self, update: MarkUpdate, now: int) -> None:
        """A futures mark price (F25): every matcher sees it, and the MARK stops fire on it. The
        change callbacks run only when a stop filled, so a quiet mark stream saves nothing."""
        fills = self._matcher.on_mark(update.symbol, update.mark, now)
        for attached in self._runs.values():
            fills += attached.matcher.on_mark(update.symbol, update.mark, now)
        if fills:
            self._changed()

    async def handle(self, event: StreamEvent) -> list[Fill]:
        if isinstance(event, StreamStatus):
            if event.state is StreamState.RECONNECTING:
                self._reconnecting.add(event.symbol)
            else:
                self._reconnecting.discard(event.symbol)
            return []
        self._seen[event.symbol] = self._clock()
        self._reconnecting.discard(event.symbol)
        if isinstance(event, OrderBook):
            fills = self._matcher.on_book(event)
            for attached in self._runs.values():
                attached.matcher.on_book(event)
        else:
            fills = self._matcher.on_trade(event)
            for attached in self._runs.values():
                attached.matcher.on_trade(event)
            self._trades.setdefault(event.symbol, deque(maxlen=5)).append(event)
            for hook in list(self._trade_hooks):
                hook(event)
        self._changed()
        await self._release_if_idle(event.symbol)
        return fills

    async def tick(self) -> list[Order]:
        now = self._clock()
        expired = self._matcher.on_tick(now)
        for attached in self._runs.values():
            attached.matcher.on_tick(now)
            attached.matcher.drain_events()
        self._changed()
        self._check_streams()
        for symbol in list(self._subscribed):
            await self._release_if_idle(symbol)
        return expired

    async def run(self) -> None:
        ticker = asyncio.create_task(self._tick_loop())
        try:
            async for event in self._stream.events():
                try:
                    await self.handle(event)
                except Exception:
                    logger.exception("live event failed; the account was rolled back")
        finally:
            ticker.cancel()

    async def close(self) -> None:
        if self._run_task is not None:
            self._run_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._run_task
            self._run_task = None
        for symbol in list(self._subscribed):
            self._subscribed.discard(symbol)
            await self._stream.unsubscribe(symbol)
        await self._stream.close()

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(_TICK_S)
            await self.tick()
            if self._bnb_source is not None and (
                self._bnb_at is None or self._clock() - self._bnb_at >= BNB_REFRESH_MS
            ):
                await self.refresh_bnb_price()

    async def _ensure(self, symbol: str) -> None:
        if symbol not in self._subscribed:
            await self._stream.subscribe(symbol)
            self._subscribed.add(symbol)
        if self._run_task is None or self._run_task.done():
            self._run_task = asyncio.create_task(self.run())

    def _check_streams(self) -> None:
        """Report a symbol whose stream went stale, and again when it recovers."""
        for symbol in list(self._stream_state):
            if symbol not in self._subscribed:
                self._stream_state.pop(symbol, None)
                self._stale_reported.discard(symbol)
        for symbol in sorted(self._subscribed):
            status = self.status(symbol)
            previous = self._stream_state.get(symbol)
            self._stream_state[symbol] = status.state
            if previous is StreamState.LIVE and status.state is StreamState.STALE:
                self._stale_reported.add(symbol)
                self._report(status)
            elif status.state is StreamState.LIVE and symbol in self._stale_reported:
                self._stale_reported.discard(symbol)
                self._report(status)

    def _report(self, status: StreamStatus) -> None:
        if self._on_stream is None:
            return
        try:
            self._on_stream(status)
        except Exception:
            logger.exception("stream status could not be recorded")

    def _any_open(self, symbol: str) -> bool:
        if self._account.open_orders(symbol):
            return True
        return any(a.account.open_orders(symbol) for a in self._runs.values())

    async def _release_if_idle(self, symbol: str) -> None:
        if symbol not in self._subscribed:
            return
        if self._watchers.get(symbol, 0) > 0 or self._any_open(symbol):
            return
        self._subscribed.discard(symbol)
        self._reconnecting.discard(symbol)
        await self._stream.unsubscribe(symbol)
