"""Builders for the F15 paper account tests: one symbol, a controllable clock, a stream that only
delivers what the test pushes, and a store that can be made to fail on a chosen commit."""

import asyncio
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.paper_book import Catalog, PaperBook
from papertrading.application.ports import StreamEvent, Ticker, TradingChange, TradingState
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import (
    LotSizeFilter,
    NotionalFilter,
    PriceFilter,
    SymbolInfo,
)
from papertrading.domain.models import OrderType, Side

D = Decimal
BTCUSDT = SymbolInfo(
    symbol="BTCUSDT",
    base_asset="BTC",
    quote_asset="USDT",
    status="TRADING",
    base_precision=8,
    quote_precision=8,
    order_types=frozenset(OrderType),
    oco_allowed=True,
    oto_allowed=True,
    price_filter=PriceFilter(D("0.01"), D("1000000"), D("0.01")),
    lot_size=LotSizeFilter(D("0.00001"), D("9000"), D("0.00001")),
    market_lot_size=LotSizeFilter(D("0"), D("9000"), D("0")),
    notional=NotionalFilter(D("5"), True, D("9000000"), False, 5),
)
SYMBOLS: dict[str, SymbolInfo] = {"BTCUSDT": BTCUSDT}
ZERO_FEES = FeeSchedule(maker=D("0"), taker=D("0"))


class Clock:
    def __init__(self, now: int = 1_000) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


class QueueStream:
    """Delivers only the events the test pushes with `push` (or handled directly)."""

    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.closed = False
        self.queue: asyncio.Queue[StreamEvent] = asyncio.Queue()

    async def subscribe(self, symbol: str) -> None:
        self.subscribed.append(symbol)

    async def unsubscribe(self, symbol: str) -> None:
        if symbol in self.subscribed:
            self.subscribed.remove(symbol)

    async def events(self):  # type: ignore[no-untyped-def]
        while True:
            yield await self.queue.get()

    async def close(self) -> None:
        self.closed = True


class FailingStore:
    """Wraps a store; the commit with number `fail_on` (1-based) raises instead of writing."""

    def __init__(self, inner: SqliteTradingStore, fail_on: int | None = None) -> None:
        self.inner = inner
        self.fail_on = fail_on
        self.commits = 0

    def load(self) -> TradingState:
        return self.inner.load()

    def commit(self, change: TradingChange) -> None:
        self.commits += 1
        if self.commits == self.fail_on:
            raise OSError("disk full (test)")
        self.inner.commit(change)

    def has_open_orders(self) -> bool:
        return self.inner.has_open_orders()

    def ledger(self, wallet: str | None, limit: int, offset: int):  # type: ignore[no-untyped-def]
        return self.inner.ledger(wallet, limit, offset)

    def events(self):  # type: ignore[no-untyped-def]
        return self.inner.events()


async def catalog_for(fees: Mapping[str, FeeSchedule] | None = None) -> Catalog:
    return dict(SYMBOLS), dict(fees or {})


def make_book(
    db_path: Path,
    clock: Clock,
    fees: Mapping[str, FeeSchedule] | None = None,
    initial: Mapping[str, Decimal] | None = None,
    fail_on: int | None = None,
    stream: QueueStream | None = None,
    db: Database | None = None,
) -> tuple[PaperBook, FailingStore, QueueStream]:
    feed = stream or QueueStream()
    store = FailingStore(SqliteTradingStore(db or Database(db_path)), fail_on)

    async def catalog() -> Catalog:
        return await catalog_for(fees)

    book = PaperBook(
        store,
        lambda: feed,
        catalog,
        clock,
        initial if initial is not None else {"USDT": D("10000")},
    )
    return book, store, feed


def book_event(t: int, asks: list[tuple[str, str]], bids: list[tuple[str, str]]) -> OrderBook:
    return OrderBook(
        "BTCUSDT",
        t,
        tuple((D(p), D(q)) for p, q in bids),
        tuple((D(p), D(q)) for p, q in asks),
    )


def trade(
    t: int, price: str, qty: str, taker: Side = Side.SELL, tid: str | None = None
) -> PublicTrade:
    return PublicTrade("BTCUSDT", t, D(price), D(qty), taker, tid)


class FakeTickerSource:
    """Serves the given tickers and trades and counts the calls, so caching is observable."""

    def __init__(self, tickers: list[Ticker], trades: list[PublicTrade]) -> None:
        self._tickers = {t.symbol: t for t in tickers}
        self._all = list(tickers)
        self._trades = list(trades)
        self.ticker_calls = 0
        self.top_calls = 0
        self.trade_calls = 0

    async def fetch_ticker(self, symbol: str) -> Ticker:
        self.ticker_calls += 1
        return self._tickers[symbol]

    async def fetch_tickers(self) -> list[Ticker]:
        self.top_calls += 1
        return list(self._all)

    async def fetch_tickers_for(self, symbols: list[str]) -> list[Ticker]:
        self.ticker_calls += 1
        return [self._tickers[s] for s in symbols if s in self._tickers]

    async def fetch_trades(self, symbol: str, limit: int) -> list[PublicTrade]:
        self.trade_calls += 1
        return self._trades[:limit]
