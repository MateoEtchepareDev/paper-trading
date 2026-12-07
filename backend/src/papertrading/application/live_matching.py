"""Live matching service: feeds the book matcher from a market stream.

Callers must not busy-poll the service or the stream. A tight asyncio.sleep(0.01)
loop starved the ccxt.pro socket on Windows; poll at >= 0.1 s or await events.
"""

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Callable, Mapping
from decimal import Decimal

from papertrading.application.ports import MarketStream, StreamEvent, StreamState, StreamStatus
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import BookMatcher, BookSettings, MatcherState
from papertrading.domain.exchange.events import Event
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Fill, Order, OrderRequest

_TICK_S = 0.25
logger = logging.getLogger("papertrading.live")


def _wall_clock_ms() -> int:
    return int(time.time() * 1000)


class LiveMatchingService:
    def __init__(
        self,
        stream: MarketStream,
        account: Account,
        symbols: Mapping[str, SymbolInfo],
        settings: BookSettings | None = None,
        clock: Callable[[], int] = _wall_clock_ms,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self._stream = stream
        self._account = account
        self._settings = settings or BookSettings()
        self._matcher = BookMatcher(account, self._settings, symbols)
        self._clock = clock
        self._on_change = on_change
        self._subscribed: set[str] = set()
        self._watchers: dict[str, int] = {}
        self._seen: dict[str, int] = {}
        self._trades: dict[str, deque[PublicTrade]] = {}
        self._reconnecting: set[str] = set()
        self._run_task: asyncio.Task[None] | None = None

    def set_on_change(self, callback: Callable[[], None] | None) -> None:
        """Called after every change that may need saving; it raises if the save fails."""
        self._on_change = callback

    async def place(self, req: OrderRequest) -> Order:
        await self._ensure(req.symbol)
        try:
            order = self._matcher.place(req, self._clock())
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

    async def cancel(self, order_id: int) -> Order:
        order = self._matcher.cancel(order_id, self._clock())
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
        for symbol in sorted({o.symbol for o in self._account.open_orders()}):
            await self._ensure(symbol)

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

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

    async def unwatch(self, symbol: str) -> None:
        remaining = self._watchers.get(symbol, 0) - 1
        if remaining > 0:
            self._watchers[symbol] = remaining
        else:
            self._watchers.pop(symbol, None)
        await self._release_if_idle(symbol)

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
        else:
            fills = self._matcher.on_trade(event)
            self._trades.setdefault(event.symbol, deque(maxlen=5)).append(event)
        self._changed()
        await self._release_if_idle(event.symbol)
        return fills

    async def tick(self) -> list[Order]:
        expired = self._matcher.on_tick(self._clock())
        self._changed()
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

    async def _ensure(self, symbol: str) -> None:
        if symbol not in self._subscribed:
            await self._stream.subscribe(symbol)
            self._subscribed.add(symbol)
        if self._run_task is None or self._run_task.done():
            self._run_task = asyncio.create_task(self.run())

    async def _release_if_idle(self, symbol: str) -> None:
        if symbol not in self._subscribed:
            return
        if self._watchers.get(symbol, 0) > 0 or self._account.open_orders(symbol):
            return
        self._subscribed.discard(symbol)
        self._reconnecting.discard(symbol)
        await self._stream.unsubscribe(symbol)
