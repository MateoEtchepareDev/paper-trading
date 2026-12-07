from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from papertrading.domain.engine.step import EquityPoint, PortfolioView
from papertrading.domain.errors import ErrorInfo
from papertrading.domain.exchange.account import AccountState
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import MatcherState
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.live.events import FeedDraft, NotifyRule, PriceAlert
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import Candle, Fill, Order

if TYPE_CHECKING:
    from papertrading.application.runs import RunRecord

TIMEFRAME_MS: dict[str, int] = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


@dataclass(frozen=True, slots=True)
class DatasetInfo:
    exchange: str
    symbol: str
    timeframe: str
    start: int
    end: int
    candles: int
    gaps: int


class MarketDataSource(Protocol):
    exchange: str

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]: ...

    async def fetch_symbols(self) -> dict[str, SymbolInfo]: ...

    async def fetch_fees(self) -> dict[str, FeeSchedule]: ...

    async def now(self) -> int: ...


class StreamState(StrEnum):
    LIVE = "live"
    STALE = "stale"
    RECONNECTING = "reconnecting"
    UNSUBSCRIBED = "unsubscribed"


@dataclass(frozen=True, slots=True)
class StreamStatus:
    symbol: str
    state: StreamState
    time: int


StreamEvent = OrderBook | PublicTrade | StreamStatus


class MarketStream(Protocol):
    """Public order book and trades for subscribed symbols, as one event sequence."""

    async def subscribe(self, symbol: str) -> None: ...

    async def unsubscribe(self, symbol: str) -> None: ...

    def events(self) -> AsyncIterator[StreamEvent]: ...

    async def close(self) -> None: ...


class CandleStore(Protocol):
    def read(
        self, exchange: str, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]: ...

    def write(
        self, exchange: str, symbol: str, timeframe: str, candles: Sequence[Candle]
    ) -> None: ...

    def coverage(self, exchange: str, symbol: str, timeframe: str) -> list[tuple[int, int]]: ...

    def fingerprint(
        self, exchange: str, symbol: str, timeframe: str, start: int, end: int
    ) -> str: ...

    def list(self) -> list[DatasetInfo]: ...


class SymbolInfoStore(Protocol):
    def load(
        self, exchange: str
    ) -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule], int] | None: ...

    def save(
        self,
        exchange: str,
        symbols: Mapping[str, SymbolInfo],
        fees: Mapping[str, FeeSchedule],
        fetched_at: int,
    ) -> None: ...


class SandboxSession(Protocol):
    """One open strategy session. `warmup` is how many more candles the strategy still needs."""

    params: Mapping[str, object]
    warmup: int

    async def step(
        self, candle: Candle, view: PortfolioView
    ) -> tuple[list[dict[str, object]], list[str]]: ...

    async def close(self) -> None: ...


class SandboxPort(Protocol):
    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: SymbolInfo,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> SandboxSession: ...


@dataclass(frozen=True, slots=True)
class RunQuery:
    symbol: str | None = None
    timeframe: str | None = None
    strategy: str | None = None
    status: str | None = None
    min_round_trips: int | None = None
    sort: str = "created"
    descending: bool = True
    limit: int = 20
    offset: int = 0


@dataclass(frozen=True, slots=True)
class RunRow:
    run_id: str
    created: int
    status: str
    strategy: str | None
    strategy_version: int | None
    symbol: str
    timeframe: str
    start: int
    end: int
    params: dict[str, object]
    total_return_pct: float | None
    buy_and_hold_return_pct: float | None
    max_drawdown_pct: float | None
    sharpe: float | None
    sortino: float | None
    calmar: float | None
    round_trips: int | None
    win_rate_pct: float | None
    profit_factor: float | None
    warnings: int
    deflated_sharpe: float | None = None
    attempts: int | None = None


@dataclass(frozen=True, slots=True)
class AttemptKey:
    """What makes an attempt distinct: the code hash, the parameters and the settings."""

    code_hash: str
    params: str
    settings: str


@dataclass(frozen=True, slots=True)
class AttemptRow:
    sharpe: float | None
    run_id: str


@dataclass(frozen=True, slots=True)
class LookRow:
    run_id: str
    key: AttemptKey


class GuardStore(Protocol):
    """Overfitting guard state: settings, attempts per epoch, frozen cutoffs and holdout looks.

    Calls are blocking, like the other stores.
    """

    def get_setting(self, key: str) -> str | None: ...

    def set_setting(self, key: str, value: str) -> None: ...

    def add_attempt(
        self,
        epoch: int,
        key: AttemptKey,
        symbol: str,
        timeframe: str,
        start: int,
        end: int,
        sharpe: float | None,
        run_id: str,
        created: int,
    ) -> None:
        """Store an attempt; the same key and period in the same epoch is stored once."""
        ...

    def attempts_overlapping(
        self, epoch: int, symbol: str, timeframe: str, start: int, end: int
    ) -> list[AttemptRow]: ...

    def cutoff_get(self, symbol: str, timeframe: str) -> int | None: ...

    def cutoff_put(self, symbol: str, timeframe: str, cutoff: int, created: int) -> None: ...

    def cutoffs(self) -> list[tuple[str, str, int]]: ...

    def cutoffs_clear(self) -> None: ...

    def look_add(
        self,
        symbol: str,
        timeframe: str,
        cutoff: int,
        key: AttemptKey,
        source_run_id: str,
        holdout_run_id: str,
        created: int,
    ) -> None: ...

    def looks(self, symbol: str, timeframe: str, cutoff: int) -> list[LookRow]: ...


class RunStore(Protocol):
    """Persistence for run records. Calls are blocking; the application runs them in a thread."""

    def save(self, record: "RunRecord") -> None: ...

    def get(self, run_id: str) -> "RunRecord | None": ...

    def search(self, query: RunQuery) -> tuple[list[RunRow], int]: ...

    def mark_interrupted(self) -> int: ...


@dataclass(frozen=True, slots=True)
class StrategyVersion:
    name: str
    version: int
    code_hash: str
    note: str | None
    saved_at: int


@dataclass(frozen=True, slots=True)
class StrategySummary:
    name: str
    latest: int
    versions: int
    last_saved: int


class StrategyStore(Protocol):
    """Named strategy versions and the code they point to (by SHA-256)."""

    def save(self, name: str, code_hash: str, note: str | None, saved_at: int) -> int:
        """Add a version, or return the latest version when code_hash equals its hash."""
        ...

    def get(self, name: str, version: int | None) -> StrategyVersion | None: ...

    def versions(self, name: str) -> list[StrategyVersion]: ...

    def list(self) -> list[StrategySummary]: ...

    def code_put(self, code_hash: str, code: str) -> None: ...

    def code_get(self, code_hash: str) -> str | None: ...


@dataclass(frozen=True, slots=True)
class BalanceRow:
    wallet: str
    asset: str
    free: Decimal
    locked: Decimal


@dataclass(frozen=True, slots=True)
class LedgerRow:
    time: int
    wallet: str
    kind: str
    asset: str
    free_delta: Decimal
    locked_delta: Decimal
    order_id: int | None = None
    trade_id: int | None = None
    note: str | None = None
    entry_id: int = 0


@dataclass(frozen=True, slots=True)
class AccountEventRow:
    time: int
    kind: str
    detail: str
    event_id: int = 0


@dataclass(frozen=True, slots=True)
class TradingState:
    initialized: bool
    balances: list[BalanceRow]
    account: AccountState
    matcher: MatcherState
    last_seen: int | None


@dataclass(frozen=True, slots=True)
class TradingChange:
    balances: list[BalanceRow]
    account: AccountState
    matcher: MatcherState
    ledger: list[LedgerRow]
    events: list[AccountEventRow]
    last_seen: int
    initialized: bool = True
    feed: list[FeedDraft] = field(default_factory=list)


class TradingStore(Protocol):
    """The paper account on disk. `commit` writes one change in one transaction, or nothing."""

    def load(self) -> TradingState: ...

    def commit(self, change: TradingChange) -> None: ...

    def has_open_orders(self) -> bool: ...

    def ledger(self, wallet: str | None, limit: int, offset: int) -> list[LedgerRow]: ...

    def events(self) -> list[AccountEventRow]: ...


@dataclass(frozen=True, slots=True)
class Ticker:
    """A public 24h ticker. `change_pct` is the 24h change in percent."""

    symbol: str
    last: Decimal
    change_pct: Decimal | None
    high: Decimal | None
    low: Decimal | None
    quote_volume: Decimal | None


class TickerSource(Protocol):
    """Public 24h tickers and recent trades over REST."""

    async def fetch_ticker(self, symbol: str) -> Ticker: ...

    async def fetch_tickers(self) -> list[Ticker]: ...

    async def fetch_tickers_for(self, symbols: list[str]) -> list[Ticker]:
        """The tickers of the given symbols; one exchange call where the exchange allows it."""
        ...

    async def fetch_trades(self, symbol: str, limit: int) -> list[PublicTrade]: ...


class ClosedCandleSource(Protocol):
    """Candles over REST for live runs. The caller keeps only the closed ones."""

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]: ...


@dataclass(frozen=True, slots=True)
class LiveRunConfig:
    """What a live run was started with. Never changes after start."""

    run_id: str
    created: int
    label: str
    code: str
    params: dict[str, object]
    seed: int
    symbol: str
    timeframe: str
    quote_asset: str
    base_asset: str
    start_quote: Decimal
    start_base: Decimal
    start_value: Decimal
    stops: RiskStops


@dataclass(frozen=True, slots=True)
class LiveRunState:
    """What changes while a run lives. `wallet` is the run's sub-wallet: asset -> (free, locked).

    `account` carries the orders and fills too, in memory. The store writes only the changed
    orders and the new fills, as separate rows (see LiveChange).
    """

    status: str
    last_candle: int | None
    wallet: dict[str, tuple[Decimal, Decimal]]
    account: AccountState
    matcher: MatcherState
    processed: int
    ended: int | None
    stop_reason: str | None
    error: ErrorInfo | None


@dataclass(frozen=True, slots=True)
class LiveRunRecord:
    config: LiveRunConfig
    state: LiveRunState


@dataclass(frozen=True, slots=True)
class LiveChange:
    """One save of a run, written in one transaction: the state, the orders that changed, the
    new fills, the new equity points, the events and the ledger rows of the run's wallet."""

    run_id: str
    state: LiveRunState
    orders: list[Order]
    fills: list[Fill]
    equity: list[EquityPoint]
    events: list[AccountEventRow]
    ledger: list[LedgerRow]
    feed: list[FeedDraft] = field(default_factory=list)


class LiveRunStore(Protocol):
    """Live runs on disk. `create` and `commit` each write one transaction, or nothing."""

    def create(self, config: LiveRunConfig, change: LiveChange) -> None: ...

    def commit(self, change: LiveChange) -> None: ...

    def load(self, run_id: str) -> LiveRunRecord | None: ...

    def active(self) -> list[LiveRunRecord]:
        """Runs that are still running, oldest first."""
        ...

    def starting(self) -> list[LiveRunRecord]:
        """Runs whose start did not finish (saved before the reservation), oldest first."""
        ...

    def unit(self) -> AbstractContextManager[Any]:
        """One transaction for this store and any others on the same database. Calls inside it
        join it and commit or roll back together."""
        ...

    def runs(self, limit: int) -> list[LiveRunRecord]:
        """The newest runs first, of any status."""
        ...

    def equity(self, run_id: str) -> list[EquityPoint]: ...

    def events(self, run_id: str) -> list[AccountEventRow]: ...

    def get_limit(self) -> int | None: ...

    def set_limit(self, value: int) -> None: ...


@dataclass(frozen=True, slots=True)
class FeedEvent:
    """A stored feed event. `id` is the cursor: increasing, never reused."""

    id: int
    time: int
    kind: str
    severity: str
    source: str
    message: str
    data: dict[str, object]


class EventStore(Protocol):
    """The append-only feed. `append` joins the transaction that is open, so an event is saved
    exactly when the change it describes is. Calls are blocking."""

    def append(self, drafts: Sequence[FeedDraft]) -> None: ...

    def after(
        self,
        cursor: int,
        kinds: frozenset[str] | None,
        source: str | None,
        min_rank: int,
        limit: int,
    ) -> list[FeedEvent]:
        """Events with id above `cursor`, oldest first."""
        ...

    def tail(
        self,
        kinds: frozenset[str] | None,
        source: str | None,
        min_rank: int,
        limit: int,
    ) -> list[FeedEvent]:
        """The newest `limit` events that match, oldest first."""
        ...

    def latest_id(self) -> int: ...

    def oldest_id(self) -> int | None:
        """The id of the oldest kept event, or None when the feed is empty."""
        ...

    def prune(self, keep: int) -> int:
        """Delete all but the newest `keep` events; returns how many were deleted."""
        ...

    def unit(self) -> AbstractContextManager[Any]: ...


class AlertStore(Protocol):
    """Price alerts, the notify rule, the webhook URL and the dispatch cursor."""

    def unit(self) -> AbstractContextManager[Any]: ...

    def add(self, alert: PriceAlert) -> None: ...

    def remove(self, alert_id: str) -> None: ...

    def alerts(self) -> list[PriceAlert]: ...

    def mark_fired(self, alert_id: str, time: int) -> None: ...

    def rule(self) -> NotifyRule | None: ...

    def set_rule(self, rule: NotifyRule) -> None: ...

    def webhook(self) -> str | None: ...

    def set_webhook(self, url: str | None) -> None: ...

    def dispatch_cursor(self) -> int | None: ...

    def set_dispatch_cursor(self, cursor: int) -> None: ...


class NotifyError(Exception):
    """A webhook post failed. `reason` is short and never contains the URL."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Notifier(Protocol):
    """Posts one JSON message. Raises NotifyError on any failure (timeout, HTTP error, network)."""

    async def post(self, url: str, payload: Mapping[str, object]) -> None: ...
