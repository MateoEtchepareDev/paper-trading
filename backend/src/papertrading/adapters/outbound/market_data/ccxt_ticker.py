"""Public Binance 24h tickers and recent trades over REST (ccxt), for the paper market view."""

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import ccxt.async_support as ccxt_async  # type: ignore[import-untyped]

from papertrading.adapters.outbound.market_data.ccxt_session import ExchangeSession
from papertrading.application.ports import Ticker
from papertrading.domain.errors import unknown_symbol_error
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.models import Side

QUOTE = "USDT"


def _binance_client() -> Any:
    return ccxt_async.binance({"enableRateLimit": True})


def _opt(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _ticker_of(symbol: str, raw: dict[str, Any]) -> Ticker:
    return Ticker(
        symbol=symbol,
        last=Decimal(str(raw["last"])),
        change_pct=_opt(raw.get("percentage")),
        high=_opt(raw.get("high")),
        low=_opt(raw.get("low")),
        quote_volume=_opt(raw.get("quoteVolume")),
    )


def _unified_symbol(client: Any, symbol: str) -> str:
    entries = (client.markets_by_id or {}).get(symbol)
    if not entries:
        raise unknown_symbol_error(symbol)
    return str(entries[0]["symbol"])


class CcxtBinanceTicker:
    def __init__(self, client_factory: Callable[[], Any] = _binance_client) -> None:
        self._session = ExchangeSession(client_factory)

    async def close(self) -> None:
        await self._session.close()

    async def fetch_ticker(self, symbol: str) -> Ticker:
        client = await self._session.markets()
        raw = await client.fetch_ticker(_unified_symbol(client, symbol))
        return _ticker_of(symbol, raw)

    async def fetch_tickers_for(self, symbols: list[str]) -> list[Ticker]:
        """The tickers of the given symbols in one exchange call (ccxt filters the 24h list)."""
        client = await self._session.markets()
        unified = [_unified_symbol(client, s) for s in symbols]
        raw = await client.fetch_tickers(unified)
        by_unified = {_unified_symbol(client, s): s for s in symbols}
        found: list[Ticker] = []
        for name, row in raw.items():
            symbol = by_unified.get(name)
            if symbol is None or row.get("last") is None:
                continue
            found.append(_ticker_of(symbol, row))
        return found

    async def fetch_tickers(self) -> list[Ticker]:
        client = await self._session.markets()
        raw = await client.fetch_tickers()
        markets = client.markets
        found: list[Ticker] = []
        for unified, row in raw.items():
            market = markets.get(unified)
            if market is None or not market.get("spot") or market.get("quote") != QUOTE:
                continue
            if row.get("last") is None:
                continue
            found.append(_ticker_of(str(market["id"]), row))
        return found

    async def fetch_trades(self, symbol: str, limit: int) -> list[PublicTrade]:
        client = await self._session.markets()
        rows = await client.fetch_trades(_unified_symbol(client, symbol), None, limit)
        return [
            PublicTrade(
                symbol=symbol,
                time=int(row["timestamp"]),
                price=Decimal(str(row["price"])),
                qty=Decimal(str(row["amount"])),
                taker_side=Side.BUY if row.get("side") == "buy" else Side.SELL,
                trade_id=None if row.get("id") is None else str(row["id"]),
            )
            for row in rows
        ]
