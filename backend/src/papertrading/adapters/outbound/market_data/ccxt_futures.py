"""F25 public USDⓈ-M data from Binance through ccxt (binanceusdm): mark price candles and the
historical funding rates. No key is used; both endpoints are public."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, TypeVar

import ccxt.async_support as ccxt_async  # type: ignore[import-untyped]

from papertrading.adapters.outbound.market_data.ccxt_session import ExchangeSession
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.errors import unknown_symbol_error
from papertrading.domain.models import Candle

_PAGE_SIZE = 1000
_RETRIES = 3
_BACKOFF_S = 0.5
MARK_PARAMS: dict[str, str] = {"price": "mark"}

T = TypeVar("T")


def _usdm_client() -> Any:
    return ccxt_async.binanceusdm({"enableRateLimit": True})


class CcxtFuturesSource:
    exchange = "binanceusdm"

    def __init__(
        self,
        client_factory: Callable[[], Any] = _usdm_client,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._session = ExchangeSession(client_factory)
        self._sleep = sleep

    async def close(self) -> None:
        await self._session.close()

    async def now(self) -> int:
        client = await self._session.client()
        return int(await self._retry(client.fetch_time))

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        step = TIMEFRAME_MS[timeframe]
        client = await self._session.markets(self._retry)
        unified = _unified_symbol(client, symbol)
        candles: list[Candle] = []
        cursor = start
        while cursor < end:
            rows = await self._retry(
                client.fetch_ohlcv, unified, timeframe, cursor, _PAGE_SIZE, MARK_PARAMS
            )
            if not rows:
                break
            candles.extend(_to_candle(row) for row in rows if cursor <= int(row[0]) < end)
            next_cursor = int(rows[-1][0]) + step
            if next_cursor <= cursor:
                break
            cursor = next_cursor
        return candles

    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[FundingPoint]:
        client = await self._session.markets(self._retry)
        unified = _unified_symbol(client, symbol)
        points: list[FundingPoint] = []
        cursor = start
        while cursor < end:
            rows = await self._retry(client.fetch_funding_rate_history, unified, cursor, _PAGE_SIZE)
            if not rows:
                break
            points.extend(_to_point(row) for row in rows if cursor <= int(row["timestamp"]) < end)
            next_cursor = int(rows[-1]["timestamp"]) + 1
            if next_cursor <= cursor:
                break
            cursor = next_cursor
        return points

    async def _retry(self, call: Callable[..., Awaitable[T]], *args: Any) -> T:
        attempt = 0
        while True:
            try:
                return await call(*args)
            except ccxt_async.NetworkError:
                if attempt >= _RETRIES:
                    raise
                await self._sleep(_BACKOFF_S * 2**attempt)
                attempt += 1


def _unified_symbol(client: Any, symbol: str) -> str:
    by_id: dict[str, list[dict[str, Any]]] = client.markets_by_id or {}
    entries = by_id.get(symbol)
    if not entries:
        raise unknown_symbol_error(symbol)
    return str(entries[0]["symbol"])


def _to_candle(row: list[Any]) -> Candle:
    return Candle(
        t=int(row[0]),
        o=float(row[1]),
        h=float(row[2]),
        l=float(row[3]),
        c=float(row[4]),
        v=float(row[5]),
    )


def _to_point(row: dict[str, Any]) -> FundingPoint:
    return FundingPoint(time=int(row["timestamp"]), rate=Decimal(str(row["fundingRate"])))
