"""The live venues of algo orders (F26 B1): spot through the paper book, futures through the
futures service (the manual owner, as the futures routes place orders). Each venue keeps the
symbol's book stream open while an algo order works on it, and sums the public trades of the last
minute for VP."""

from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal

from papertrading.application.futures_matching import FuturesMatching
from papertrading.application.futures_requests import FUTURES_OWNER, place_manual
from papertrading.application.paper_book import PaperBook
from papertrading.domain.errors import unknown_symbol_error
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Order, OrderRequest

MINUTE_MS = 60_000
_KEEP_MS = 2 * MINUTE_MS
_ZERO = Decimal("0")


class TradeVolume:
    """The qty of the public trades of each symbol in the last two minutes."""

    def __init__(self) -> None:
        self._trades: dict[str, deque[tuple[int, Decimal]]] = {}

    def add(self, trade: PublicTrade) -> None:
        trades = self._trades.setdefault(trade.symbol, deque())
        trades.append((trade.time, trade.qty))
        while trades and trades[0][0] < trade.time - _KEEP_MS:
            trades.popleft()

    def last_minute(self, symbol: str, now: int) -> Decimal:
        return sum(
            (qty for t, qty in self._trades.get(symbol, ()) if now - MINUTE_MS <= t < now),
            _ZERO,
        )


def _mid(bid: Decimal | None, ask: Decimal | None) -> Decimal | None:
    return None if bid is None or ask is None else (bid + ask) / 2


class SpotAlgoVenue:
    def __init__(self, book: PaperBook) -> None:
        self._book = book
        self._volume = TradeVolume()
        self._hooked = False

    def _hook(self) -> None:
        if not self._hooked:
            self._book.live.add_on_trade(self._volume.add)
            self._hooked = True

    async def info(self, symbol: str) -> SymbolInfo:
        await self._book.ensure_started()
        symbols = self._book.symbols
        if symbol not in symbols:
            raise unknown_symbol_error(symbol)
        return symbols[symbol]

    async def hold(self, symbol: str) -> None:
        self._hook()
        await self._book.live.watch(symbol)

    async def release(self, symbol: str) -> None:
        await self._book.live.unwatch(symbol)

    async def reference(self, symbol: str) -> Decimal | None:
        live = self._book.live
        if live.latest_book(symbol) is None:
            await live.wait_for_book(symbol)
        book = live.latest_book(symbol)
        mid = None if book is None else _mid(book.best_bid(), book.best_ask())
        return mid if mid is not None else live.last_price(symbol)

    async def book_top(self, symbol: str) -> tuple[Decimal | None, Decimal | None]:
        book = self._book.live.latest_book(symbol)
        return (None, None) if book is None else (book.best_bid(), book.best_ask())

    def minute_volume(self, symbol: str, now: int) -> Decimal:
        return self._volume.last_minute(symbol, now)

    async def place(self, req: OrderRequest) -> Order:
        return await self._book.live.place(req)

    async def cancel(self, order_id: int) -> None:
        await self._book.live.cancel(order_id)

    def children(self, order_ids: list[int]) -> list[Order]:
        return [self._book.account.order(order_id) for order_id in order_ids]


class FuturesAlgoVenue:
    def __init__(
        self,
        service: Callable[[], FuturesMatching],
        symbols: Callable[[], Awaitable[Mapping[str, SymbolInfo]]],
    ) -> None:
        self._service = service
        self._symbols = symbols
        self._volume = TradeVolume()
        self._hooked = False

    def _hook(self, matching: FuturesMatching) -> None:
        if not self._hooked:
            matching.add_on_trade(self._volume.add)
            self._hooked = True

    async def info(self, symbol: str) -> SymbolInfo:
        symbols = await self._symbols()
        if symbol not in symbols:
            raise unknown_symbol_error(symbol)
        return symbols[symbol]

    async def hold(self, symbol: str) -> None:
        matching = self._service()
        self._hook(matching)
        await matching.watch(symbol)

    async def release(self, symbol: str) -> None:
        await self._service().unwatch(symbol)

    async def reference(self, symbol: str) -> Decimal | None:
        matching = self._service()
        mid = None
        book = matching.latest_book(symbol)
        if book is not None:
            mid = _mid(book.best_bid(), book.best_ask())
        return mid if mid is not None else matching.mark(symbol)

    async def book_top(self, symbol: str) -> tuple[Decimal | None, Decimal | None]:
        book = self._service().latest_book(symbol)
        return (None, None) if book is None else (book.best_bid(), book.best_ask())

    def minute_volume(self, symbol: str, now: int) -> Decimal:
        return self._volume.last_minute(symbol, now)

    async def place(self, req: OrderRequest) -> Order:
        return await place_manual(self._service(), req)

    async def cancel(self, order_id: int) -> None:
        await self._service().cancel(FUTURES_OWNER, order_id)

    def children(self, order_ids: list[int]) -> list[Order]:
        account = self._service().account(FUTURES_OWNER)
        return [account.order(order_id) for order_id in order_ids]
