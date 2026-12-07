from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, TypeVar

import ccxt.async_support as ccxt_async  # type: ignore[import-untyped]

from papertrading.adapters.outbound.market_data.binance_rules import parse_symbol_info
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.domain.errors import unknown_symbol_error
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle

_PAGE_SIZE = 1000
_RETRIES = 3
_BACKOFF_S = 0.5
_DEFAULT_FEE = FeeSchedule()

T = TypeVar("T")


def _binance_client() -> Any:
    return ccxt_async.binance({"enableRateLimit": True})


class CcxtBinanceSource:
    exchange = "binance"

    def __init__(
        self,
        client_factory: Callable[[], Any] = _binance_client,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._factory = client_factory
        self._sleep = sleep

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        step = TIMEFRAME_MS[timeframe]
        client = self._factory()
        try:
            await self._retry(client.load_markets)
            unified = _unified_symbol(client, symbol)
            candles: list[Candle] = []
            cursor = start
            while cursor < end:
                rows = await self._retry(client.fetch_ohlcv, unified, timeframe, cursor, _PAGE_SIZE)
                if not rows:
                    break
                candles.extend(_to_candle(row) for row in rows if cursor <= int(row[0]) < end)
                next_cursor = int(rows[-1][0]) + step
                if next_cursor <= cursor:
                    break
                cursor = next_cursor
            return candles
        finally:
            await client.close()

    async def fetch_symbols(self) -> dict[str, SymbolInfo]:
        client = self._factory()
        try:
            markets = await self._retry(client.load_markets)
        finally:
            await client.close()
        symbols: dict[str, SymbolInfo] = {}
        for market in markets.values():
            if not market.get("spot"):
                continue
            try:
                info = parse_symbol_info(market["info"])
            except (KeyError, TypeError, ValueError):
                continue
            symbols[info.symbol] = info
        return symbols

    async def fetch_fees(self) -> dict[str, FeeSchedule]:
        client = self._factory()
        try:
            markets = await self._retry(client.load_markets)
        finally:
            await client.close()
        return {
            str(market["id"]): _fee_of(market) for market in markets.values() if market.get("spot")
        }

    async def now(self) -> int:
        client = self._factory()
        try:
            return int(await self._retry(client.fetch_time))
        finally:
            await client.close()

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


def _fee_of(market: dict[str, Any]) -> FeeSchedule:
    maker = market.get("maker")
    taker = market.get("taker")
    return FeeSchedule(
        maker=_DEFAULT_FEE.maker if maker is None else Decimal(str(maker)),
        taker=_DEFAULT_FEE.taker if taker is None else Decimal(str(taker)),
    )
