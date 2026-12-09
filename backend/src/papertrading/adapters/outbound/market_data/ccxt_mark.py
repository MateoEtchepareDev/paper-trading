"""F25 live mark prices and funding rates from Binance USDⓈ-M through ccxt Pro (the public
mark price stream, no key). One task per subscribed symbol pushes updates into one queue."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from decimal import Decimal
from typing import Any

from papertrading.application.ports import MarkUpdate
from papertrading.domain.errors import unknown_symbol_error

_QUEUE_LIMIT = 1000


def _pro_usdm() -> Any:
    import ccxt.pro as ccxt_pro  # type: ignore[import-untyped]

    return ccxt_pro.binanceusdm({"enableRateLimit": True})


def parse_mark_update(symbol: str, ticker: Mapping[str, Any]) -> MarkUpdate:
    """The Binance raw fields: p is the mark price, r the funding rate, E the event time."""
    info = ticker.get("info") or {}
    mark = info.get("p", ticker.get("last"))
    if mark is None:
        raise unknown_symbol_error(symbol)
    rate = info.get("r", "0")
    time = info.get("E", ticker.get("timestamp"))
    if time is None:
        raise unknown_symbol_error(symbol)
    return MarkUpdate(
        symbol=symbol,
        mark=Decimal(str(mark)),
        funding_rate=Decimal(str(rate or "0")),
        time=int(str(time)),
    )


class CcxtMarkStream:
    def __init__(self, client_factory: Callable[[], Any] = _pro_usdm) -> None:
        self._client_factory = client_factory
        self._client: Any = None
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._queue: asyncio.Queue[MarkUpdate | BaseException] = asyncio.Queue(_QUEUE_LIMIT)

    async def subscribe(self, symbol: str) -> None:
        if symbol in self._tasks:
            return
        client = self._connect()
        await client.load_markets()
        unified = _unified_symbol(client, symbol)
        self._tasks[symbol] = asyncio.create_task(self._pump(client, symbol, unified))

    async def unsubscribe(self, symbol: str) -> None:
        task = self._tasks.pop(symbol, None)
        if task is not None:
            task.cancel()

    async def updates(self) -> AsyncIterator[MarkUpdate]:
        while True:
            item = await self._queue.get()
            if isinstance(item, BaseException):
                raise item
            yield item

    async def close(self) -> None:
        for symbol in list(self._tasks):
            await self.unsubscribe(symbol)
        if self._client is not None:
            await self._client.close()
            self._client = None

    def _connect(self) -> Any:
        if self._client is None:
            self._client = self._client_factory()
        return self._client

    async def _pump(self, client: Any, symbol: str, unified: str) -> None:
        try:
            while True:
                ticker = await client.watch_mark_price(unified)
                await self._queue.put(parse_mark_update(symbol, ticker))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self._queue.put(error)


def _unified_symbol(client: Any, symbol: str) -> str:
    by_id: dict[str, list[dict[str, Any]]] = client.markets_by_id or {}
    entries = by_id.get(symbol)
    if not entries:
        raise unknown_symbol_error(symbol)
    return str(entries[0]["symbol"])
