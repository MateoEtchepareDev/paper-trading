"""Pydantic request and response models for the REST API. Money values are decimal strings."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.metrics.report import Metrics
from papertrading.domain.metrics.round_trips import RoundTrip
from papertrading.domain.models import Fill, Order


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorBody(BaseModel):
    code: str
    message: str
    hint: str | None = None
    details: dict[str, str] = Field(default_factory=dict[str, str])


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class GuideOut(BaseModel):
    guide: str
    timeframes: list[str]
    symbols: list[str]
    holdout: str
    holdout_pct: float
    examples: dict[str, str]


class DatasetOut(BaseModel):
    exchange: str
    symbol: str
    timeframe: str
    start: int
    end: int
    candles: int
    gaps: int


class StoredCandleOut(BaseModel):
    time: int
    open: str
    high: str
    low: str
    close: str
    volume: str


class StoredCandlesOut(BaseModel):
    exchange: str
    symbol: str
    timeframe: str
    requested_timeframe: str
    resampled_from: str | None
    start: int
    end: int
    holdout_cutoff: int | None
    count: int
    candles: list[StoredCandleOut]


class DownloadIn(Body):
    symbol: str
    timeframe: str
    start: str | int
    end: str | int


class DownloadOut(BaseModel):
    symbol: str
    timeframe: str
    start: int
    end: int
    downloaded: int
    already_stored: int
    gaps: list[list[int]]
    warnings: list[str]


class ValidateIn(Body):
    code: str
    symbol: str
    timeframe: str
    params: dict[str, Any] = Field(default_factory=dict[str, Any])


class ValidationOut(BaseModel):
    ok: bool
    params: dict[str, Any]
    warmup: int
    bars: int
    intents: int
    rejected: list[ErrorBody]
    note: str | None


class StrategySummaryOut(BaseModel):
    name: str
    latest: int
    versions: int
    last_saved: int


class SaveIn(Body):
    name: str
    code: str
    note: str | None = None


class SaveOut(BaseModel):
    name: str
    version: int
    created: bool
    params: dict[str, Any]
    warmup: int


class StrategyVersionOut(BaseModel):
    name: str
    version: int
    code_hash: str
    note: str | None
    saved_at: int


class StrategyDetailOut(StrategyVersionOut):
    code: str
    params: dict[str, Any]
    warmup: int


class RunIn(Body):
    symbol: str
    timeframe: str
    start: str | int
    end: str | int
    code: str | None = None
    strategy: str | None = None
    params: dict[str, Any] = Field(default_factory=dict[str, Any])
    initial_quote: float = 10000.0
    bar_magnifier: bool = False
    seed: int = 0
    market: str = "spot"  # F25: spot or futures
    leverage: int | None = None  # futures; None takes the symbol's saved setting
    margin_mode: str | None = None
    position_mode: str | None = None
    trigger_price_type: str | None = None


class FuturesSettingIn(BaseModel):
    leverage: int
    margin_mode: str = "ISOLATED"
    position_mode: str = "ONE_WAY"
    trigger_price_type: str = "LAST"


class MetricsOut(BaseModel):
    total_return_pct: float | None
    buy_and_hold_return_pct: float | None
    annual_return_pct: float | None
    max_drawdown_pct: float | None
    sharpe: float | None
    sortino: float | None
    calmar: float | None
    round_trips: int
    win_rate_pct: float | None
    profit_factor: float | None
    fees_paid: float
    net_profit: float
    final_equity: float
    deflated_sharpe: float | None
    attempts: int | None
    psr: float | None
    t_stat: float | None
    return_ci_low_pct: float | None
    return_ci_high_pct: float | None
    ambiguous_candles: int = 0
    magnifier_resolved: int = 0
    magnifier_missing: int = 0
    magnifier_still_ambiguous: int = 0


class NoticeOut(BaseModel):
    code: str
    message: str
    values: dict[str, float | int | str]


class GuardOut(BaseModel):
    holdout: str
    attempts: int | None
    deflated_sharpe: float | None
    psr: float | None
    t_stat: float | None
    return_ci_low_pct: float | None
    return_ci_high_pct: float | None


class ReportOut(BaseModel):
    run_id: str
    status: str
    metrics: Metrics | None
    guard: GuardOut
    notices: list[NoticeOut]


class DifferenceOut(BaseModel):
    field: str
    values: dict[str, str]


class RequestOut(BaseModel):
    strategy: str | None
    strategy_version: int | None
    code_hash: str
    symbol: str
    timeframe: str
    start: int
    end: int
    params: dict[str, Any]
    initial_quote: str
    slippage_bps: str
    max_volume_pct: str | None
    bar_magnifier: bool
    seed: int
    code: str | None = None


class RunOut(BaseModel):
    run_id: str
    status: str
    kind: str
    source_run_id: str | None
    bars: int
    quote_asset: str
    fingerprint: str | None
    warnings: list[str]
    notices: list[NoticeOut]
    error: ErrorBody | None
    metrics: MetricsOut | None
    request: RequestOut


class RunRowOut(BaseModel):
    run_id: str
    created: int
    status: str
    strategy: str | None
    strategy_version: int | None
    symbol: str
    timeframe: str
    start: int
    end: int
    params: dict[str, Any]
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
    deflated_sharpe: float | None
    attempts: int | None


class RunListOut(BaseModel):
    total: int
    offset: int
    limit: int
    runs: list[RunRowOut]


class CompareRowOut(BaseModel):
    run_id: str
    status: str
    strategy: str | None
    strategy_version: int | None
    total_return_pct: float | None
    buy_and_hold_return_pct: float | None
    max_drawdown_pct: float | None
    sharpe: float | None
    round_trips: int | None
    deflated_sharpe: float | None
    attempts: int | None


class CompareOut(BaseModel):
    runs: list[CompareRowOut]
    differences: list[str]
    difference_items: list[DifferenceOut]
    best_by_sharpe: str | None


class TradesPage(BaseModel):
    run_id: str
    total: int
    offset: int
    limit: int
    items: list[RoundTrip]


class OrdersPage(BaseModel):
    run_id: str
    total: int
    offset: int
    limit: int
    items: list[Order]


class FillsPage(BaseModel):
    run_id: str
    total: int
    offset: int
    limit: int
    items: list[Fill]


class LogsPage(BaseModel):
    run_id: str
    total: int
    offset: int
    limit: int
    items: list[str]


class EquityOut(BaseModel):
    run_id: str
    total: int
    points: list[EquityPoint]
    benchmark: list[EquityPoint]


class HoldoutOut(BaseModel):
    run_id: str
    holdout_run_id: str
    cutoff: int
    looks: int
    in_sample: MetricsOut | None
    holdout: MetricsOut | None
    warnings: list[str]
    notices: list[NoticeOut]


class HoldoutSettingIn(Body):
    holdout_pct: float


class CutoffOut(BaseModel):
    symbol: str
    timeframe: str
    cutoff: int


class LimitsOut(BaseModel):
    max_live_runs: int
    backtest_max_wait_s: float


class FeesOut(BaseModel):
    use_bnb: bool
    maker: str
    taker: str


class FeeSettingIn(Body):
    use_bnb: bool


class SettingsOut(BaseModel):
    fees: FeesOut
    holdout_pct: float
    holdout: str
    cutoffs: list[CutoffOut]
    attempts_epoch: int
    limits: LimitsOut
    admin: bool


class AlgoOrderIn(Body):
    symbol: str
    side: str
    kind: str
    quantity: str
    duration_s: int
    market: str = "spot"
    urgency: str | None = None
    limit_price: str | None = None
    reduce_only: bool = False
    position_side: str = "BOTH"


class PlaceOrderIn(Body):
    symbol: str
    side: str
    type: str | None = None
    quantity: str | None = None
    quote: str | None = None
    percent: str | None = None
    price: str | None = None
    stop: str | None = None
    take_profit: str | None = None
    trailing_bips: int | None = None
    tif: str | None = None
    client_order_id: str | None = None
    market: str = "spot"  # F25: spot or futures (live USDⓈ-M)
    reduce_only: bool = False  # futures only
    position_side: str = "BOTH"  # futures only: BOTH, LONG or SHORT
    close_position: bool = False  # F26 futures: STOP_MARKET or TAKE_PROFIT_MARKET only
    good_till_date: int | None = None  # F26 futures: with tif GTD, ms since epoch
    stop_loss: str | None = None  # F26 futures: an attached stop loss (take_profit is the TP)
    callback_rate: str | None = None  # F26 futures: TRAILING_STOP_MARKET, 0.1 to 20 percent


class PositionStopsIn(Body):
    """F26 futures: a live position's take profit and stop loss, placed now (closePosition)."""

    symbol: str
    position_side: str = "BOTH"
    take_profit: str | None = None
    stop_loss: str | None = None


class LegIn(Body):
    type: str
    quantity: str | None = None
    price: str | None = None
    stop: str | None = None


class OrderListIn(Body):
    """An OTO (one pending leg) or OTOCO (two: above and below) spot list (F26 A1)."""

    symbol: str
    side: str
    list_type: str
    working: LegIn
    pending: list[LegIn]
    tif: str | None = None


class LockOut(BaseModel):
    asset: str
    amount: str


class OrderOut(BaseModel):
    order_id: int
    client_order_id: str
    symbol: str
    side: str
    type: str
    status: str
    time_in_force: str | None
    orig_qty: str
    orig_quote_order_qty: str | None
    executed_qty: str
    cummulative_quote_qty: str
    price: str | None
    stop_price: str | None
    trailing_delta: int | None
    order_list_id: int  # -1 when the order is not part of an OCO pair
    source: str
    source_id: str | None
    time: int
    update_time: int
    locked: LockOut | None = None
    close_position: bool = False  # F26 futures
    good_till_date: int | None = None  # F26 futures: GTD expiry in ms


class CancelOut(BaseModel):
    canceled: list[OrderOut]
    released: dict[str, str]


class FillOut(BaseModel):
    trade_id: int
    order_id: int
    symbol: str
    side: str
    price: str
    qty: str
    quote_qty: str
    commission: str
    commission_asset: str
    is_maker: bool
    time: int


class PositionOut(BaseModel):
    asset: str
    quantity: str
    avg_cost: str | None
    last_price: str | None
    value_usdt: str | None
    unrealized_usdt: str | None
    realized_usdt: str


class FuturesPositionOut(BaseModel):
    symbol: str
    side: str
    size: str
    entry_price: str
    mark_price: str
    liquidation_price: str | None
    margin_ratio: str
    margin: str
    leverage: int
    unrealized_usdt: str


class FuturesLiveIn(Body):
    leverage: int | None = None
    margin_mode: str | None = None
    position_mode: str | None = None
    trigger_price_type: str | None = None  # LAST or MARK, per symbol


class BracketsIn(Body):
    """The tiers of one symbol, lowest notional first. Each tier: floor, cap (null for the last),
    max_leverage, mmr and cum (optional; derived when left out). Checked by the service."""

    tiers: Any = None


class BalanceOut(BaseModel):
    asset: str
    free: str
    locked: str
    value_usdt: str | None


class SubWalletOut(BaseModel):
    """The sub-wallet a live run reserved from spot. Its owner is "live:<run_id>"."""

    owner: str
    run_id: str
    balances: list[BalanceOut]


class LedgerOut(BaseModel):
    entry_id: int
    time: int
    wallet: str
    kind: str
    asset: str
    free_delta: str
    locked_delta: str
    order_id: int | None
    trade_id: int | None
    note: str | None


class TransferIn(Body):
    asset: str
    amount: str
    from_wallet: str = Field(alias="from")
    to: str


class AmountIn(Body):
    asset: str
    amount: str


class ResetIn(Body):
    balances: dict[str, str] = Field(default_factory=lambda: {"USDT": "10000"})


class MarketOut(BaseModel):
    symbol: str
    status: str
    last_price: str | None
    tick_size: str
    step_size: str
    min_qty: str
    min_notional: str | None
    maker_fee: str
    taker_fee: str
    stream: str
    bids: list[list[str]]
    asks: list[list[str]]


class TickerOut(BaseModel):
    symbol: str
    last_price: str
    change_pct: str | None
    high: str | None
    low: str | None
    quote_volume: str | None


class PublicTradeOut(BaseModel):
    trade_id: str | None
    time: int
    price: str
    qty: str
    taker_side: str


class CandleOut(BaseModel):
    time: int
    open: str
    high: str
    low: str
    close: str
    volume: str


class SymbolOut(BaseModel):
    symbol: str
    venue: str
    asset_class: str
    status: str
    base_asset: str
    quote_asset: str
    tick_size: str
    lot_step: str
    min_notional: str | None


class AddSymbolIn(Body):
    symbol: str
    asset_class: str


class MarginIn(Body):
    """A margin command. mode is CROSS or ISOLATED; symbol is the USDT pair when ISOLATED.
    leverage is optional: omitted, the account keeps the leverage it was opened with (else 3)."""

    asset: str
    amount: str
    mode: str = "CROSS"
    symbol: str | None = None
    leverage: int | None = None


class MarginTransferIn(MarginIn):
    to_margin: bool
