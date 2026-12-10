from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from papertrading.domain.agent.evaluation import Outcome
from papertrading.domain.agent.limits import Allowed, Limits, SupervisorLimits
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


@dataclass(frozen=True, slots=True)
class MarkUpdate:
    """One public mark price update of a USDⓈ-M contract, with the funding rate it reports."""

    symbol: str
    mark: Decimal
    funding_rate: Decimal
    time: int


class MarkPriceStream(Protocol):
    """Public mark prices and funding rates (F25) for subscribed symbols."""

    async def subscribe(self, symbol: str) -> None: ...

    async def unsubscribe(self, symbol: str) -> None: ...

    def updates(self) -> AsyncIterator[MarkUpdate]: ...

    async def close(self) -> None: ...


class FetchedRangeStore(Protocol):
    def fetched(self, venue: str, symbol: str, timeframe: str) -> list[tuple[int, int]]: ...

    def mark_fetched(
        self, venue: str, symbol: str, timeframe: str, start: int, end: int
    ) -> None: ...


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
    sweep_id: str | None = None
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
    sweep_id: str | None = None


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


@dataclass(frozen=True, slots=True)
class SweepRow:
    """A parameter sweep as stored (F22). `grid` holds the expanded values of each swept name."""

    sweep_id: str
    strategy: str | None
    strategy_version: int | None
    code_hash: str
    symbol: str
    timeframe: str
    start: int
    end: int
    settings: dict[str, str | int | None]
    params: dict[str, object]
    grid: dict[str, list[object]]
    status: str
    attempts: int
    created: int
    run_ids: list[str]
    finished: int | None = None
    error: ErrorInfo | None = None


class SweepStore(Protocol):
    """Persistence for sweeps. Calls are blocking; the application runs them in a thread."""

    def save(self, row: SweepRow) -> None: ...

    def get(self, sweep_id: str) -> SweepRow | None: ...

    def recent(self, limit: int) -> list[SweepRow]: ...

    def finish(
        self, sweep_id: str, status: str, finished: int, error: ErrorInfo | None
    ) -> None: ...

    def mark_interrupted(self, finished: int) -> int: ...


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
    parent_agent_id: str | None = None  # a supervisor session's child run (F33): funded from it
    market: str = "spot"  # F25: "futures" runs trade USDⓈ-M contracts from the futures wallet
    stop_on_liquidation: bool = False  # F26: a futures bot run ends at its first liquidation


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

    def of_parent(self, agent_id: str) -> list[LiveRunRecord]:
        """The child runs of a supervisor session, oldest first."""
        ...

    def starts_since(self, agent_id: str, since: int) -> int:
        """Child runs of a session created at or after `since`."""
        ...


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


@dataclass(frozen=True, slots=True)
class AgentConfig:
    """An agent session's settings, fixed at start except the limits (tighten, loosen)."""

    agent_id: str
    created: int
    symbols: tuple[str, ...]
    quote_asset: str
    timeframe: str
    budget: Decimal
    start_value: Decimal
    instructions: str | None
    limits: Limits
    take_profit_pct: Decimal | None
    stop_below: Mapping[str, Decimal]
    stop_above: Mapping[str, Decimal]
    silent_pause: bool
    driver: str = "external"
    wake_timeout_s: int = 180
    call_cap: int = 100
    token_cap: int = 1_500_000
    kind: str = "trade"
    allowed: tuple[Allowed, ...] = ()
    supervisor: SupervisorLimits = field(default_factory=SupervisorLimits)
    rebalance: Mapping[str, Any] | None = None  # F21: the setup of a bot.rebalance session
    market: str = "spot"  # F25: "futures" sessions trade USDⓈ-M contracts from the futures wallet


@dataclass(frozen=True, slots=True)
class AgentState:
    """What changes while a session runs. Orders and fills are stored in their own rows."""

    status: str
    pause_reason: str | None
    stop_reason: str | None
    ended: int | None
    last_candle: int | None
    wakes: int
    pending: str | None
    unanswered: int
    wake_time: int | None
    prev_wake: int | None
    day_start: int
    day_equity: Decimal
    resume_at: int | None
    open_refusals: tuple[Mapping[str, str], ...]
    recent_refusals: tuple[int, ...]
    cancelled: tuple[int, ...]
    decision_mark: int
    briefing: Mapping[str, str] | None
    prices: Mapping[str, Decimal]
    wallet: Mapping[str, tuple[Decimal, Decimal]]
    account: AccountState
    matcher: MatcherState
    thinking: str | None = None  # the trigger of the wake being answered by the built-in driver
    children: tuple[str, ...] = ()  # child runs started or stopped since the last decision


@dataclass(frozen=True, slots=True)
class AgentRecord:
    config: AgentConfig
    state: AgentState


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    """One journal row. `decision_id` is 0 until the store gives it one."""

    time: int
    trigger: str
    action: str
    reasoning: str
    driver: str
    confidence: Decimal | None = None
    next_check: str | None = None
    model: str | None = None
    orders_placed: tuple[int, ...] = ()
    orders_cancelled: tuple[int, ...] = ()
    refusals: tuple[Mapping[str, str], ...] = ()
    tokens_in: int | None = None
    tokens_out: int | None = None
    briefing_hash: str | None = None
    briefing_text: str | None = None
    decision_id: int = 0
    latency_ms: int | None = None
    model_calls: int = 0
    tool_calls: str | None = None
    children: tuple[str, ...] = ()
    outcome: Outcome | None = None  # filled in later by F34 (None while not stored)


@dataclass(frozen=True, slots=True)
class AgentChange:
    """One save of a session, written in one transaction with the feed events it causes."""

    agent_id: str
    state: AgentState
    orders: list[Order]
    fills: list[Fill]
    equity: list[EquityPoint]
    events: list[AccountEventRow]
    ledger: list[LedgerRow]
    feed: list[FeedDraft] = field(default_factory=list[FeedDraft])
    decisions: list[DecisionRecord] = field(default_factory=list[DecisionRecord])
    config: AgentConfig | None = None


class AgentStore(Protocol):
    """Agent sessions on disk. `create` and `commit` each write one transaction, or nothing."""

    def create(self, config: AgentConfig, change: AgentChange) -> None: ...

    def commit(self, change: AgentChange) -> None: ...

    def load(self, agent_id: str) -> AgentRecord | None: ...

    def live(self) -> list[AgentRecord]:
        """Sessions that are running or paused, oldest first."""
        ...

    def starting(self) -> list[AgentRecord]:
        """Sessions whose start did not finish, oldest first."""
        ...

    def finished_with_funds(self) -> list[AgentRecord]:
        """Stopped or failed sessions; recovery checks each for funds left in its wallet."""
        ...

    def unit(self) -> AbstractContextManager[Any]: ...

    def recent(self, limit: int) -> list[AgentRecord]:
        """The newest sessions first, of any status."""
        ...

    def count_active(self) -> int:
        """Sessions that are starting, running or paused."""
        ...

    def equity(self, agent_id: str) -> list[EquityPoint]: ...

    def events(self, agent_id: str) -> list[AccountEventRow]: ...

    def decisions(self, agent_id: str, limit: int, offset: int) -> list[DecisionRecord]:
        """The newest decisions first."""
        ...

    def all_decisions(self, agent_id: str) -> list[DecisionRecord]:
        """Every journal row of a session, oldest first."""
        ...

    def pending_outcomes(self) -> list[str]:
        """Sessions with a decision whose outcome is not final, oldest session first."""
        ...

    def set_outcomes(self, agent_id: str, outcomes: Sequence[tuple[int, Outcome]]) -> None:
        """Store the outcome of each (decision_id, outcome) of one session, in one transaction."""
        ...

    def builtin_usage(self, since: int, agent_id: str | None) -> tuple[int, int]:
        """Model calls and tokens of the built-in driver since `since`, for one session or all."""
        ...

    def get_max_agents(self) -> int | None: ...

    def set_max_agents(self, value: int) -> None: ...


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One tool call the model asked for; `arguments` is a dict whatever the provider sent."""

    id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ModelMessage:
    """The one message shape inside the app. Adapters convert it to each provider's format."""

    role: str  # system, user, assistant or tool
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    tool_name: str | None = None


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: Mapping[str, Any]  # a JSON schema of the arguments


@dataclass(frozen=True, slots=True)
class ModelReply:
    text: str
    tool_calls: tuple[ToolCall, ...]
    tokens_in: int
    tokens_out: int
    latency_ms: int


class ModelError(Exception):
    """A model call that failed. `code` is one of model_unreachable, model_timeout,
    model_bad_reply or model_refused; `message` never carries an API key."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ModelClient(Protocol):
    async def chat(
        self,
        messages: Sequence[ModelMessage],
        tools: Sequence[ToolSpec],
        max_tokens: int,
    ) -> ModelReply: ...


@dataclass(frozen=True, slots=True)
class ReplayRow:
    """A bar replay session (F27). Its state is rebuilt from the events, in order."""

    replay_id: str
    symbol: str
    timeframe: str
    start: int
    end: int
    initial_quote: str
    bar_magnifier: bool
    status: str  # "open" or "stopped"
    created: int
    revealed: int
    stopped: int | None = None
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class ReplayEvent:
    kind: str  # reveal, place, cancel or stop
    payload: str  # JSON


class ReplayStore(Protocol):
    """Persistence for replay sessions (F27). Calls are blocking; the application runs them in a
    thread. Each call is one transaction."""

    def create(self, row: ReplayRow, events: Sequence[ReplayEvent]) -> None: ...

    def get(self, replay_id: str) -> ReplayRow | None: ...

    def events(self, replay_id: str) -> list[ReplayEvent]: ...

    def open_count(self) -> int: ...

    def append(self, replay_id: str, events: Sequence[ReplayEvent], revealed: int) -> None: ...

    def stop(
        self, replay_id: str, events: Sequence[ReplayEvent], run_id: str, stopped: int
    ) -> None: ...
