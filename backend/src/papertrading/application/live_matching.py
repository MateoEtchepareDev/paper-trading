"""Live matching service: feeds the book matcher from a market stream.

Callers must not busy-poll the service or the stream. A tight asyncio.sleep(0.01)
loop starved the ccxt.pro socket on Windows; poll at >= 0.1 s or await events.
"""

import asyncio
import contextlib
import time
from collections.abc import Callable, Mapping

from papertrading.application.ports import MarketStream, StreamEvent, StreamState, StreamStatus
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.book_matcher import BookMatcher, BookSettings
from papertrading.domain.exchange.events import Event
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Fill, Order, OrderRequest

_TICK_S = 0.25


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
    ) -> None:
        self._stream = stream
        self._account = account
        self._settings = settings or BookSettings()
        self._matcher = BookMatcher(account, self._settings, symbols)
        self._clock = clock
        self._subscribed: set[str] = set()
        self._watchers: dict[str, int] = {}
        self._seen: dict[str, int] = {}
        self._reconnecting: set[str] = set()
        self._run_task: asyncio.Task[None] | None = None

    async def place(self, req: OrderRequest) -> Order:
        await self._ensure(req.symbol)
        try:
            return self._matcher.place(req, self._clock())
        finally:
            await self._release_if_idle(req.symbol)

    async def cancel(self, order_id: int) -> Order:
        order = self._matcher.cancel(order_id, self._clock())
        await self._release_if_idle(order.symbol)
        return order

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
        await self._release_if_idle(event.symbol)
        return fills

    async def tick(self) -> list[Order]:
        expired = self._matcher.on_tick(self._clock())
        for symbol in list(self._subscribed):
            await self._release_if_idle(symbol)
        return expired

    async def run(self) -> None:
        ticker = asyncio.create_task(self._tick_loop())
        try:
            async for event in self._stream.events():
                await self.handle(event)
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
