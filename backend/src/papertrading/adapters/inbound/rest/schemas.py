"""Pydantic request and response models for the REST API. Money values are decimal strings."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from papertrading.domain.engine.step import EquityPoint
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
    seed: int = 0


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


class HoldoutOut(BaseModel):
    run_id: str
    holdout_run_id: str
    cutoff: int
    looks: int
    in_sample: MetricsOut | None
    holdout: MetricsOut | None
    warnings: list[str]


class HoldoutSettingIn(Body):
    holdout_pct: float


class CutoffOut(BaseModel):
    symbol: str
    timeframe: str
    cutoff: int


class LimitsOut(BaseModel):
    max_live_runs: int
    backtest_max_wait_s: float


class SettingsOut(BaseModel):
    holdout_pct: float
    holdout: str
    cutoffs: list[CutoffOut]
    attempts_epoch: int
    limits: LimitsOut
