"""Backtest requests, run records and the in-memory run registry (U6)."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from secrets import token_hex

from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.errors import ErrorInfo
from papertrading.domain.metrics.report import Metrics
from papertrading.domain.metrics.round_trips import RoundTrip
from papertrading.domain.models import Fill, Order


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True)
class BacktestRequest:
    code: str
    symbol: str
    timeframe: str
    start: int
    end: int
    params: Mapping[str, object] = field(default_factory=dict[str, object])
    initial_quote: Decimal = Decimal("10000")
    slippage_bps: Decimal = Decimal("2")
    max_volume_pct: Decimal | None = None
    seed: int = 0
    name: str | None = None


@dataclass
class RunRecord:
    run_id: str
    request: BacktestRequest
    status: RunStatus = RunStatus.QUEUED
    quote_asset: str = ""
    fingerprint: str | None = None
    bars: int = 0
    gaps: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])
    metrics: Metrics | None = None
    round_trips: list[RoundTrip] = field(default_factory=list[RoundTrip])
    equity_curve: list[EquityPoint] = field(default_factory=list[EquityPoint])
    orders: list[Order] = field(default_factory=list[Order])
    fills: list[Fill] = field(default_factory=list[Fill])
    rejected: list[ErrorInfo] = field(default_factory=list[ErrorInfo])
    logs: list[str] = field(default_factory=list[str])
    warnings: list[str] = field(default_factory=list[str])
    error: ErrorInfo | None = None
    timings: dict[str, int] = field(default_factory=dict[str, int])


class RunRegistry:
    def __init__(self, new_id: Callable[[], str] | None = None) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._new_id = new_id or _new_run_id

    def create(self, request: BacktestRequest, queued_at: int) -> RunRecord:
        run_id = self._new_id()
        while run_id in self._runs:
            run_id = self._new_id()
        record = RunRecord(run_id=run_id, request=request, timings={"queued": queued_at})
        self._runs[run_id] = record
        return record

    def get(self, run_id: str) -> RunRecord | None:
        return self._runs.get(run_id)


def _new_run_id() -> str:
    return f"r-{token_hex(4)}"
