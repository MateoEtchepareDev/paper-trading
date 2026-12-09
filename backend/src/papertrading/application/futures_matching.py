"""F25 live futures matching (B1, B2). Each owner's futures account is matched on the book stream
like a spot account (F14), through `OwnerAccount`, whose every change is one journal command.
Mark updates drive funding, liquidation, margin calls and the MARK stops. A futures run takes its
quote cash from the futures wallet and gives the free part back when it is released."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from decimal import Decimal
from typing import Protocol

from papertrading.application.futures_live import FuturesJournal, LiveFutures
from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.ports import MarketStream, MarkUpdate, StreamEvent
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.errors import (
    DomainError,
    ErrorInfo,
    insufficient_balance_error,
    shape_error,
)
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book_matcher import BookSettings, MatcherState
from papertrading.domain.exchange.brackets import BracketBook
from papertrading.domain.exchange.events import Event
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.funding_clock import funding_times_between
from papertrading.domain.exchange.futures import MarginMode, PositionMode
from papertrading.domain.exchange.futures_account import FuturesAccount, PositionView
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet, Wallets
from papertrading.domain.live.events import FeedDraft
from papertrading.domain.models import Candle, Fill, Order, OrderRequest

KEY_PREFIX = "F-"
MARK_TIMEFRAME = "1h"
logger = logging.getLogger("papertrading.futures")


class MarkStream(Protocol):
    async def subscribe(self, symbol: str) -> None: ...

    def updates(self) -> AsyncIterator[MarkUpdate]: ...

    async def close(self) -> None: ...


class FundingHistory(Protocol):
    """The public history recovery reads: funding rates and mark candles (ccxt or offline)."""

    async def fetch_funding_rates(
        self, symbol: str, start: int, end: int
    ) -> list[FundingPoint]: ...

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]: ...


def key_of(owner: str) -> str:
    return KEY_PREFIX + owner


class OwnerAccount:
    """The matching view of one owner's futures account. Each change is one journal command."""

    def __init__(self, futures: LiveFutures, owner: str) -> None:
        self._futures = futures
        self._owner = owner

    def _account(self) -> FuturesAccount:
        return self._futures.account(self._owner)

    def place(self, req: OrderRequest, ref_price: Decimal, now: int) -> Order:
        return self._futures.place(self._owner, req, ref_price, now)

    def place_oco(
        self, above: OrderRequest, below: OrderRequest, ref_price: Decimal, now: int
    ) -> tuple[Order, Order]:
        raise shape_error("type", "OCO orders are not available for futures yet (F26)")

    def cancel(self, order_id: int, now: int) -> Order:
        return self._futures.cancel(self._owner, order_id, now)

    def order(self, order_id: int) -> Order:
        return self._account().order(order_id)

    def open_orders(self, symbol: str | None = None) -> list[Order]:
        return self._account().open_orders(symbol)

    def fills(self) -> list[Fill]:
        return self._account().fills()

    def apply_fill(
        self, order_id: int, price: Decimal, qty: Decimal, is_maker: bool, now: int
    ) -> Fill:
        return self._futures.fill(self._owner, order_id, price, qty, is_maker, now)

    def expire(self, order_id: int, now: int) -> Order:
        return self._futures.expire(self._owner, order_id, now)

    def mark_triggered(self, order_id: int, now: int) -> None:
        self._futures.trigger(self._owner, order_id, now)

    def triggered_ids(self) -> frozenset[int]:
        return self._account().triggered_ids()

    def drain_events(self) -> list[Event]:
        return []


class FuturesMatching:
    """Live futures on the book stream: one matcher per owner, the mark loop, recovery at start,
    and the futures wallet hand-over for runs."""

    def __init__(
        self,
        futures: LiveFutures,
        matching: LiveMatchingService,
        marks: MarkStream,
        history: FundingHistory,
        wallets: Wallets,
        clock: Callable[[], int],
        persist: Callable[[], None] | None = None,
    ) -> None:
        self._futures = futures
        self._matching = matching
        self._marks = marks
        self._history = history
        self._wallets = wallets
        self._clock = clock
        self._persist = persist or (lambda: None)
        self._recovered = False

    def account(self, owner: str) -> FuturesAccount:
        return self._futures.account(owner)

    def position_views(self, owner: str, symbol: str | None = None) -> list[PositionView]:
        """Positions with mark, liquidation price and margin ratio. A symbol without a mark
        since this start is left out until its first mark update."""
        account = self._futures.account(owner)
        symbols = [symbol] if symbol else sorted({p.symbol for p in account.positions()})
        views: list[PositionView] = []
        for name in symbols:
            mark = self._futures.mark(name)
            if mark is not None:
                views += account.views(name, mark)
        return views

    def mark(self, symbol: str) -> Decimal | None:
        """The last mark price of `symbol` seen on the mark stream since this start."""
        return self._futures.mark(symbol)

    async def handle(self, event: StreamEvent) -> list[Fill]:
        """One book or trade event of the futures stream (the stream loop, or a test's feed)."""
        return await self._matching.handle(event)

    def set_leverage(self, owner: str, symbol: str, leverage: int) -> None:
        self._futures.set_leverage(owner, symbol, leverage, self._clock())

    def set_margin_mode(self, owner: str, symbol: str, mode: MarginMode) -> None:
        self._futures.set_margin_mode(owner, symbol, mode, self._clock())

    def set_position_mode(self, owner: str, mode: PositionMode) -> None:
        self._futures.set_position_mode(owner, mode, self._clock())

    def set_trigger_price_type(self, owner: str, symbol: str, trigger: str) -> None:
        """The trigger of the stops `owner` places on `symbol` from now on."""
        self._futures.set_trigger_price_type(owner, symbol, trigger, self._clock())

    def attach(self, owner: str, on_change: Callable[[], None] | None = None) -> str:
        """The matcher key of `owner`, attached to the book stream once. Its triggered stops and
        trailing peaks come back from the journal, so a stop that fired before a restart does not
        fire again and a trailing stop keeps its peak. `on_change` runs after each change of the
        owner's matcher (a futures session's own fills wake it through it)."""
        key = key_of(owner)
        if key in self._matching.attached():
            return key
        account = OwnerAccount(self._futures, owner)

        def changed() -> None:
            self._save_trails(owner)
            if on_change is not None:
                on_change()

        self._matching.attach(key, account, changed)
        trails = self._futures.trails(owner)
        self._matching.restore_of(key, MatcherState(account.triggered_ids(), trails, {}))
        return key

    def _save_trails(self, owner: str) -> None:
        """Journal the trailing peaks when a book or trade moved them."""
        trails = self._matching.snapshot_of(key_of(owner)).trails
        if trails == self._futures.trails(owner):
            return
        self._futures.set_trails(owner, trails, self._clock())
        self._persist()

    async def watch(self, symbol: str) -> None:
        """Subscribe to the symbol's book, so that market orders have a reference price."""
        await self._matching.watch(symbol)

    async def place(self, owner: str, req: OrderRequest) -> Order:
        key = self.attach(owner)
        await self._marks.subscribe(req.symbol)
        return await self._matching.place_for(key, req)

    async def cancel(self, owner: str, order_id: int) -> Order:
        return await self._matching.cancel_for(self.attach(owner), order_id)

    async def recover(self) -> list[FeedDraft]:
        """At start, once: attach every owner, charge the funding times that passed while the app
        was down, and subscribe the books of the open orders. A second call changes nothing."""
        if self._recovered:
            return []
        self._recovered = True
        now = self._clock()
        for owner in self._futures.owners():
            self.attach(owner)
        table = await self._funding_table(now)
        drafts = self._futures.recover(now, lambda symbol, time: table.get((symbol, time)))
        await self._matching.resume()
        return drafts

    def on_mark(self, update: MarkUpdate) -> list[FeedDraft]:
        """Funding, liquidation and margin calls first, then the MARK stops, in time order."""
        drafts = self._futures.on_mark(update.symbol, update.mark, update.funding_rate, update.time)
        self._matching.on_mark(update, update.time)
        return drafts

    async def run_marks(self) -> None:
        """The mark loop: one update after another until the stream ends or fails."""
        try:
            async for update in self._marks.updates():
                self.on_mark(update)
        except Exception:
            logger.exception("the mark price stream stopped")

    def fund(self, owner: str, amount: Decimal) -> None:
        """Move `amount` of the futures wallet's quote cash into the owner's account."""
        asset = self._futures.account(owner).quote_asset
        free = self._wallets.futures.balance(asset).free
        if free < amount:
            raise insufficient_balance_error(asset, amount, free)
        self._futures.deposit(owner, amount, self._clock())
        self._wallets.futures.debit_free(asset, amount)
        self._persist()

    def release(self, owner: str) -> Decimal:
        """Give the owner's free quote cash back to the futures wallet. Refused while the owner
        holds positions or open orders, because their margin is still locked."""
        account = self._futures.account(owner)
        if account.positions() or account.open_orders():
            raise shape_error("owner", "close the positions and cancel the orders before release")
        asset = account.quote_asset
        amount = account.wallet.balance(asset).free
        if amount > Decimal(0):
            self._futures.withdraw(owner, amount, self._clock())
            self._wallets.futures.credit(asset, amount)
            self._persist()
        return amount

    async def close(self) -> None:
        await self._matching.close()
        await self._marks.close()

    async def _funding_table(self, now: int) -> dict[tuple[str, int], tuple[Decimal, Decimal]]:
        """(rate, mark) at each funding time that is still to be charged, from the public history.
        A time without its rate or its mark candle is left out, so it waits for the next start."""
        table: dict[tuple[str, int], tuple[Decimal, Decimal]] = {}
        for symbol, cursor in self._cursors().items():
            times = funding_times_between(cursor, now)
            if not times:
                continue
            points = await self._history.fetch_funding_rates(symbol, cursor, now)
            rates = {point.time: point.rate for point in points}
            candles = await self._history.fetch_mark_candles(
                symbol, MARK_TIMEFRAME, cursor - _HOUR_MS, now
            )
            for time in times:
                rate = rates.get(time)
                mark = _mark_at(candles, time)
                if rate is not None and mark is not None:
                    table[(symbol, time)] = (rate, mark)
        return table

    def _cursors(self) -> dict[str, int]:
        cursors: dict[str, int] = {}
        for owner in self._futures.owners():
            for symbol, cursor in self._futures.cursors(owner).items():
                cursors[symbol] = min(cursor, cursors.get(symbol, cursor))
        return cursors


_HOUR_MS = 3_600_000


def _mark_at(candles: list[Candle], time: int) -> Decimal | None:
    """The close of the mark candle that contains `time`."""
    containing = [c for c in candles if c.t <= time < c.t + _HOUR_MS]
    return Decimal(str(containing[-1].c)) if containing else None


class FuturesLive:
    """Live futures as the app runs it. Started once at lifespan start: the journal is replayed,
    the book stream is attached, recovery runs, and then the mark loop starts. Closed at
    shutdown."""

    def __init__(
        self,
        journal: FuturesJournal,
        symbols: Callable[[], Awaitable[Mapping[str, SymbolInfo]]],
        brackets: Callable[[], BracketBook],
        book_stream: Callable[[], MarketStream],
        marks: MarkStream,
        history: FundingHistory,
        wallets: Wallets,
        clock: Callable[[], int],
        persist: Callable[[], None] | None = None,
        settings: BookSettings | None = None,
        fees: FeeSchedule | None = None,
    ) -> None:
        self._journal = journal
        self._symbols = symbols
        self._brackets = brackets
        self._book_stream = book_stream
        self._marks = marks
        self._history = history
        self._wallets = wallets
        self._clock = clock
        self._persist = persist
        self._settings = settings or BookSettings()
        self._fees = fees or FeeSchedule()
        self._service: FuturesMatching | None = None
        self._mark_task: asyncio.Task[None] | None = None

    @property
    def started(self) -> bool:
        return self._service is not None

    @property
    def service(self) -> FuturesMatching:
        if self._service is None:
            raise DomainError(
                ErrorInfo(
                    code="futures_unavailable",
                    message="Live futures are not running.",
                    hint="the app starts them at its start; check the log for the error",
                )
            )
        return self._service

    async def start(self) -> list[FeedDraft]:
        """Build the service and recover it. A second call changes nothing and returns []."""
        if self._service is not None:
            return []
        symbols = dict(await self._symbols())
        brackets = self._brackets()

        def new_account() -> FuturesAccount:
            return FuturesAccount(symbols, brackets, self._fees, QUOTE_ASSET, _ZERO)

        futures = LiveFutures(self._journal, new_account)
        spot = Account(Wallet(), symbols, FeeSchedule(), owner_id="futures")
        matching = LiveMatchingService(
            self._book_stream(), spot, symbols, self._settings, self._clock
        )
        service = FuturesMatching(
            futures,
            matching,
            self._marks,
            self._history,
            self._wallets,
            self._clock,
            self._persist,
        )
        self._service = service
        drafts = await service.recover()
        self._mark_task = asyncio.create_task(service.run_marks())
        return drafts

    async def close(self) -> None:
        if self._mark_task is not None:
            self._mark_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._mark_task
            self._mark_task = None
        if self._service is not None:
            await self._service.close()


QUOTE_ASSET = "USDT"
_ZERO = Decimal(0)
