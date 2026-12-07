"""One ccxt client per adapter, reused across calls, with the markets loaded once. Creating a
client and loading markets on every call cost about 2.5 s each against Binance; the adapter's
`close()` releases the client at shutdown."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


async def _direct(call: Callable[..., Awaitable[Any]], *args: Any) -> Any:
    return await call(*args)


class ExchangeSession:
    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._client: Any | None = None
        self._loaded = False
        self._lock = asyncio.Lock()

    async def client(self) -> Any:
        """The shared client, created on first use; markets are not loaded here."""
        if self._client is None:
            self._client = self._factory()
        return self._client

    async def markets(self, retry: Callable[..., Awaitable[Any]] = _direct) -> Any:
        """The shared client with its markets loaded (once; a failed load is retried next time)."""
        client = await self.client()
        if not self._loaded:
            async with self._lock:
                if not self._loaded:
                    await retry(client.load_markets)
                    self._loaded = True
        return client

    async def close(self) -> None:
        client, self._client, self._loaded = self._client, None, False
        if client is not None:
            await client.close()
