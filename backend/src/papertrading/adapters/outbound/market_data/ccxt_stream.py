import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import ccxt.pro as ccxt_pro  # type: ignore[import-untyped]

from papertrading.application.ports import StreamEvent, StreamState, StreamStatus
from papertrading.domain.errors import unknown_symbol_error
from papertrading.domain.exchange.book import MAX_BOOK_LEVELS, Level, OrderBook, PublicTrade
from papertrading.domain.models import Side

_BACKOFF_MIN_S = 1.0
_BACKOFF_MAX_S = 30.0
_STALE_S = 10.0


def _wall_clock_ms() -> int:
    return int(time.time() * 1000)


def _pro_client() -> Any:
    return ccxt_pro.binance({"enableRateLimit": True})


def _usdm_client() -> Any:
    return ccxt_pro.binanceusdm({"enableRateLimit": True})


@dataclass(slots=True)
class _Feed:
    exchange: Any
    tasks: list[asyncio.Task[None]]


def _unified_symbol(exchange: Any, symbol: str) -> str:
    entries: list[dict[str, Any]] | None = (exchange.markets_by_id or {}).get(symbol)
    if not entries:
        raise unknown_symbol_error(symbol)
    return str(entries[0]["symbol"])


def _levels(rows: list[list[Any]]) -> tuple[Level, ...]:
    levels: list[Level] = []
    for row in rows[:MAX_BOOK_LEVELS]:
        qty = Decimal(str(row[1]))
        if qty > 0:
            levels.append((Decimal(str(row[0])), qty))
    return tuple(levels)


def book_from_ccxt(symbol: str, raw: dict[str, Any], now: int) -> OrderBook:
    stamp = raw.get("timestamp")
    time_ms = int(stamp) if stamp is not None else now
    return OrderBook(symbol, time_ms, _levels(raw.get("bids", [])), _levels(raw.get("asks", [])))


def trades_from_ccxt(symbol: str, raw: list[dict[str, Any]]) -> list[PublicTrade]:
    trades: list[PublicTrade] = []
    for item in raw:
        side = item.get("side")
        if side not in ("buy", "sell"):
            continue
        trades.append(
            PublicTrade(
                symbol,
                int(item["timestamp"]),
                Decimal(str(item["price"])),
                Decimal(str(item["amount"])),
                Side.BUY if side == "buy" else Side.SELL,
                None if item.get("id") is None else str(item["id"]),
            )
        )
    return trades


class CcxtBinanceStream:
    """Public Binance spot book and trades over websockets, one exchange client per symbol."""

    def __init__(
        self,
        client_factory: Callable[[], Any] = _pro_client,
        clock: Callable[[], int] = _wall_clock_ms,
    ) -> None:
        self._factory = client_factory
        self._clock = clock
        self._queue: asyncio.Queue[StreamEvent | None] = asyncio.Queue()
        self._feeds: dict[str, _Feed] = {}

    async def subscribe(self, symbol: str) -> None:
        if symbol in self._feeds:
            return
        exchange = self._factory()
        try:
            await exchange.load_markets()
            unified = _unified_symbol(exchange, symbol)
        except BaseException:
            await exchange.close()
            raise
        tasks = [
            asyncio.create_task(self._pump_book(symbol, unified, exchange)),
            asyncio.create_task(self._pump_trades(symbol, unified, exchange)),
        ]
        self._feeds[symbol] = _Feed(exchange, tasks)

    async def unsubscribe(self, symbol: str) -> None:
        feed = self._feeds.pop(symbol, None)
        if feed is None:
            return
        for task in feed.tasks:
            task.cancel()
        await asyncio.gather(*feed.tasks, return_exceptions=True)
        await feed.exchange.close()

    async def events(self) -> AsyncIterator[StreamEvent]:
        while True:
            item = await self._queue.get()
            if item is None:
                return
            if item.symbol in self._feeds:
                yield item

    async def close(self) -> None:
        for symbol in list(self._feeds):
            await self.unsubscribe(symbol)
        self._queue.put_nowait(None)

    async def _pump_book(self, symbol: str, unified: str, exchange: Any) -> None:
        def call() -> Awaitable[Any]:
            return exchange.watch_order_book(unified, MAX_BOOK_LEVELS)

        async for raw in self._pump(symbol, call):
            self._queue.put_nowait(book_from_ccxt(symbol, raw, self._clock()))

    async def _pump_trades(self, symbol: str, unified: str, exchange: Any) -> None:
        def call() -> Awaitable[Any]:
            return exchange.watch_trades(unified)

        async for raw in self._pump(symbol, call):
            for trade in trades_from_ccxt(symbol, raw):
                self._queue.put_nowait(trade)

    async def _pump(self, symbol: str, call: Callable[[], Awaitable[Any]]) -> AsyncIterator[Any]:
        """Yield each update from `call`, reporting stale and reconnecting states on the way."""
        backoff = _BACKOFF_MIN_S
        degraded: StreamState | None = None
        while True:
            try:
                update = await asyncio.wait_for(call(), timeout=_STALE_S)
            except TimeoutError:
                if degraded is not StreamState.STALE:
                    degraded = StreamState.STALE
                    self._report(symbol, StreamState.STALE)
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                degraded = StreamState.RECONNECTING
                self._report(symbol, StreamState.RECONNECTING)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX_S)
                continue
            backoff = _BACKOFF_MIN_S
            if degraded is not None:
                degraded = None
                self._report(symbol, StreamState.LIVE)
            yield update

    def _report(self, symbol: str, state: StreamState) -> None:
        self._queue.put_nowait(StreamStatus(symbol, state, self._clock()))


def usdm_stream() -> CcxtBinanceStream:
    """Public Binance USDⓈ-M futures book and trades (the live futures matcher's stream)."""
    return CcxtBinanceStream(client_factory=_usdm_client)
