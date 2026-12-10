"""The paper account in memory and on disk: wallets, orders and fills, with a ledger.

Every change is saved in one store transaction: the balances, the orders, the new fills, the
ledger rows and the events. If the save fails, the in-memory state is loaded again from the
database before the error is raised, so memory and disk agree.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from decimal import ROUND_HALF_EVEN, Decimal

from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.ports import (
    AccountEventRow,
    BalanceRow,
    LedgerRow,
    MarketStream,
    StreamStatus,
    TradingChange,
    TradingState,
    TradingStore,
)
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book_matcher import BookSettings, MatcherState
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.positions import realized_by_quote
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallets
from papertrading.domain.live.events import (
    PAPER_SOURCE,
    EventKind,
    FeedDraft,
    draft,
    fill_drafts,
    status_drafts,
)
from papertrading.domain.models import Fill, Order, OrderStatus

Key = tuple[str, str]
Amounts = tuple[Decimal, Decimal]
Balances = dict[Key, Amounts]
Catalog = tuple[dict[str, SymbolInfo], Mapping[str, FeeSchedule]]
_ZERO = Decimal("0")
# Money in ledger notes is written to 8 decimal places; the stored amounts stay exact.
_NOTE_STEP = Decimal("0.00000001")
_SPOT = "spot"


LAST_SEEN_EVERY_MS = 10_000  # how often last_seen is saved while nothing else changes


class PaperBook:
    def __init__(
        self,
        store: TradingStore,
        stream_factory: Callable[[], MarketStream],
        catalog: Callable[[], Awaitable[Catalog]],
        clock: Callable[[], int],
        initial_balances: Mapping[str, Decimal],
        settings: BookSettings | None = None,
        on_stream: Callable[[StreamStatus], None] | None = None,
        bnb_price: Callable[[], Awaitable[Decimal | None]] | None = None,
    ) -> None:
        self._store = store
        self._on_stream = on_stream
        self._bnb_price = bnb_price
        self._pending_feed: list[FeedDraft] = []
        self._persisted_status: dict[int, OrderStatus] = {}
        self._stream_factory = stream_factory
        self._catalog = catalog
        self._clock = clock
        self._initial = dict(initial_balances)
        self._settings = settings
        self._lock = asyncio.Lock()
        self._started = False
        self._symbols: dict[str, SymbolInfo] = {}
        self._fees: dict[str, FeeSchedule] = {}
        self._wallets = Wallets()
        self._account: Account | None = None
        self._live: LiveMatchingService | None = None
        self._committed: Balances = {}
        self._persisted_version = -1
        self._persisted_matcher = MatcherState(frozenset(), {}, {})
        self._pending_ledger: list[LedgerRow] = []
        self._held = 0  # > 0 while a stop holds back matcher saves (see hold)
        self._persisted_fills = 0
        self._pending_events: list[AccountEventRow] = []
        self._last_seen: int | None = None
        self._saved_at = 0

    @property
    def started(self) -> bool:
        return self._started

    @property
    def symbols(self) -> dict[str, SymbolInfo]:
        return self._symbols

    @property
    def fees(self) -> dict[str, FeeSchedule]:
        return self._fees

    def set_use_bnb(self, value: bool) -> None:
        """Pay fees in BNB (or not) from the next fill on; the symbols' tiers do not change."""
        for symbol, fee in self._fees.items():
            self._fees[symbol] = replace(fee, use_bnb=value)

    @property
    def wallets(self) -> Wallets:
        return self._wallets

    @property
    def account(self) -> Account:
        if self._account is None:
            raise _unavailable()
        return self._account

    @property
    def live(self) -> LiveMatchingService:
        if self._live is None:
            raise _unavailable()
        return self._live

    async def ensure_started(self) -> None:
        if self._started:
            return
        async with self._lock:
            if self._started:
                return
            symbols, fees = await self._catalog()
            self._start(symbols, fees)
            self._note_gap()
        await self.live.resume()

    async def watch(self, symbol: str) -> None:
        """Stream a symbol's book and trades (the margin accounts' prices, F28)."""
        await self.ensure_started()
        await self.live.watch(symbol)

    async def unwatch(self, symbol: str) -> None:
        await self.live.unwatch(symbol)

    async def wait_for_fresh_book(self, symbol: str, since: int) -> object:
        await self.ensure_started()
        return await self.live.wait_for_fresh_book(symbol, since)

    async def resume_if_open(self) -> None:
        if self._store.has_open_orders():
            await self.ensure_started()

    async def close(self) -> None:
        if self._live is not None:
            await self._live.close()

    def note_ledger(self, rows: list[LedgerRow]) -> None:
        """Ledger rows saved with the next write, in the same transaction as the balance change."""
        self._pending_ledger.extend(rows)

    def write(
        self, kind: str, mutate: Callable[[], None], also: Callable[[], None] | None = None
    ) -> None:
        """Apply a wallet change and save it as one ledger entry of `kind`. `also` writes more
        in the same transaction (see LiveControl). If it or the save fails, the caller reloads."""
        self._require_started()
        before = self._wallets.snapshot()
        try:
            mutate()
            self._commit(kind, also)
        except Exception:
            # Every wallet the unit touched, reservations included, goes back to its saved
            # amounts; the caller then reloads the spot, futures and matcher from disk.
            self._wallets.restore(before)
            raise

    def reload(self) -> None:
        """Load the saved state again, dropping anything not saved."""
        self._reload()

    @contextmanager
    def hold(self) -> Iterator[None]:
        """Hold back matcher saves until the block ends. A stop saves its fills with its release,
        in one transaction, instead of as separate saves that could land before a failure."""
        self._held += 1
        try:
            yield
        finally:
            self._held -= 1

    def persist(self) -> None:
        """Save whatever the live matcher changed. Called after every matcher change."""
        if not self._started or self._held:
            return
        if not self._dirty():
            # Refresh last_seen now and then, so a later restart reports the real pause start.
            now = self._clock()
            if not self.account.open_orders() or now - self._saved_at < LAST_SEEN_EVERY_MS:
                return
        self._commit(None)

    def ledger(self, wallet: str | None, limit: int, offset: int) -> list[LedgerRow]:
        return self._store.ledger(wallet, limit, offset)

    def events(self) -> list[AccountEventRow]:
        return self._store.events()

    def balances(self) -> list[BalanceRow]:
        return [
            BalanceRow(w, a, f, locked) for (w, a), (f, locked) in sorted(self._balances().items())
        ]

    def _require_started(self) -> None:
        if not self._started:
            raise _unavailable()

    def _start(self, symbols: Mapping[str, SymbolInfo], fees: Mapping[str, FeeSchedule]) -> None:
        self._symbols = dict(symbols)
        self._fees = dict(fees)
        self._account = Account(self._wallets.spot, self._symbols, self._fees)
        self._live = LiveMatchingService(
            self._stream_factory(),
            self._account,
            self._symbols,
            self._settings,
            self._clock,
            on_change=self.persist,
            on_stream=self._on_stream,
            bnb_price=self._bnb_price,
        )
        state = self._store.load()
        self._started = True
        self._last_seen = state.last_seen
        if state.initialized:
            self._apply(state)
            return
        self._wallets.spot.replace(self._initial)
        self._commit("top_up")

    def _note_gap(self) -> None:
        """Record the time the app was down while orders were open. Nothing fills for it."""
        last_seen = self._last_seen
        if last_seen is None or not self.account.open_orders():
            return
        now = self._clock()
        if now > last_seen:
            detail = f"from {last_seen} to {now}"
            self._pending_events.append(AccountEventRow(now, "matching_paused", detail))
            self._pending_ledger.append(
                LedgerRow(now, _SPOT, "matching_paused", "USDT", _ZERO, _ZERO, note=detail)
            )
            self._pending_feed.append(
                draft(EventKind.MATCHING_PAUSED, now, PAPER_SOURCE, f"matching paused {detail}")
            )
        self._commit(None)

    def _apply(self, state: TradingState) -> None:
        spot_free, spot_locked, fut_free, fut_locked = _split(state.balances)
        self._wallets.spot.restore(spot_free, spot_locked)
        self._wallets.futures.restore(fut_free, fut_locked)
        self.account.restore(state.account)
        self.live.restore(state.matcher)
        self._pending_events = []
        self._pending_ledger = []
        self._pending_feed = []
        self._mark(self._balances(), state.matcher, _statuses(state.account.orders))

    def _reload(self) -> None:
        self._pending_ledger = []
        self._pending_events = []
        self._pending_feed = []
        self._apply(self._store.load())

    def _dirty(self) -> bool:
        return (
            self.account.version != self._persisted_version
            or self.live.snapshot() != self._persisted_matcher
            or self._balances() != self._committed
        )

    def _mark(
        self, balances: Balances, matcher: MatcherState, statuses: dict[int, OrderStatus]
    ) -> None:
        self._committed = balances
        self._persisted_version = self.account.version
        self._persisted_matcher = matcher
        self._persisted_fills = len(self.account.fills())
        self._persisted_status = statuses

    def _commit(self, kind: str | None, also: Callable[[], None] | None = None) -> None:
        now = self._clock()
        self._saved_at = now
        balances = self._balances()
        matcher = self.live.snapshot()
        fills = self.account.fills()
        new_fills = fills[self._persisted_fills :]
        ledger = self._pending_ledger + self._ledger(kind, balances, new_fills, now)
        state = self.account.state()
        statuses = _statuses(state.orders)
        feed = [
            *self._pending_feed,
            *fill_drafts(now, new_fills, {o.order_id: o for o in state.orders}, PAPER_SOURCE),
            *status_drafts(now, PAPER_SOURCE, self._persisted_status, state.orders),
        ]
        change = TradingChange(
            balances=[
                BalanceRow(w, a, f, locked) for (w, a), (f, locked) in sorted(balances.items())
            ],
            account=state,
            matcher=matcher,
            ledger=ledger,
            events=list(self._pending_events),
            last_seen=now,
            feed=feed,
        )
        try:
            self._store.commit(change)
            if also is not None:
                also()
        except Exception:
            if also is None:
                self._reload()
            raise
        self._pending_events = []
        self._pending_ledger = []
        self._pending_feed = []
        self._mark(balances, matcher, statuses)

    def _balances(self) -> Balances:
        out: Balances = {}
        for name, wallet in (("spot", self._wallets.spot), ("futures", self._wallets.futures)):
            for balance in wallet.balances():
                out[(name, balance.asset)] = (balance.free, balance.locked)
        return out

    def _ledger(
        self, kind: str | None, after: Balances, new_fills: list[Fill], now: int
    ) -> list[LedgerRow]:
        before = self._committed
        fee_back: dict[str, Decimal] = {}
        rows: list[LedgerRow] = []
        for fill in new_fills:
            if fill.commission > _ZERO:
                fee_back[fill.commission_asset] = (
                    fee_back.get(fill.commission_asset, _ZERO) + fill.commission
                )
                rows.append(
                    LedgerRow(
                        now,
                        _SPOT,
                        "fee",
                        fill.commission_asset,
                        -fill.commission,
                        _ZERO,
                        fill.order_id,
                        fill.trade_id,
                    )
                )
        for key in sorted(set(before) | set(after)):
            rows += self._balance_rows(kind, key, before, after, fee_back, new_fills, now)
        rows += self._realized_rows(new_fills, now)
        return rows

    def _balance_rows(
        self,
        kind: str | None,
        key: Key,
        before: Balances,
        after: Balances,
        fee_back: dict[str, Decimal],
        new_fills: list[Fill],
        now: int,
    ) -> list[LedgerRow]:
        wallet, asset = key
        bf, bl = before.get(key, (_ZERO, _ZERO))
        af, al = after.get(key, (_ZERO, _ZERO))
        free_delta = af - bf
        locked_delta = al - bl
        if new_fills:
            row_kind = "trade"
            if wallet == _SPOT:
                free_delta += fee_back.get(asset, _ZERO)
        else:
            row_kind = kind or ("reservation" if locked_delta > _ZERO else "release")
        if free_delta == _ZERO and locked_delta == _ZERO:
            return []
        return [LedgerRow(now, wallet, row_kind, asset, free_delta, locked_delta)]

    def _realized_rows(self, new_fills: list[Fill], now: int) -> list[LedgerRow]:
        if not new_fills:
            return []
        before = realized_by_quote(self.account.fills()[: self._persisted_fills], self._symbols)
        after = realized_by_quote(self.account.fills(), self._symbols)
        rows: list[LedgerRow] = []
        for quote in sorted(after):
            delta = after[quote] - before.get(quote, _ZERO)
            if delta != _ZERO:
                rows.append(
                    LedgerRow(
                        now,
                        _SPOT,
                        "realized_pnl",
                        quote,
                        _ZERO,
                        _ZERO,
                        note=fmt_decimal(delta.quantize(_NOTE_STEP, rounding=ROUND_HALF_EVEN)),
                    )
                )
        return rows


def _statuses(orders: Iterable[Order]) -> dict[int, OrderStatus]:
    return {o.order_id: o.status for o in orders}


def _split(
    rows: list[BalanceRow],
) -> tuple[dict[str, Decimal], dict[str, Decimal], dict[str, Decimal], dict[str, Decimal]]:
    spot_free: dict[str, Decimal] = {}
    spot_locked: dict[str, Decimal] = {}
    fut_free: dict[str, Decimal] = {}
    fut_locked: dict[str, Decimal] = {}
    for row in rows:
        if row.wallet == _SPOT:
            spot_free[row.asset] = row.free
            spot_locked[row.asset] = row.locked
        else:
            fut_free[row.asset] = row.free
            fut_locked[row.asset] = row.locked
    return spot_free, spot_locked, fut_free, fut_locked


def _unavailable() -> DomainError:
    return DomainError(
        ErrorInfo(
            code="trading_unavailable",
            message="Paper trading is not started yet.",
            hint="Retry in a moment; the account starts on first use",
        )
    )
