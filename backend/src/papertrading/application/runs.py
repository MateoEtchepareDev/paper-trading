"""Backtest requests, run records, the run registry and the history use cases (U6 to U8)."""

import asyncio
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from secrets import token_hex
from typing import TYPE_CHECKING, Any

from papertrading.application.ports import TIMEFRAME_MS, RunQuery, RunRow
from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.guard.warnings import Notice
from papertrading.domain.metrics.report import Metrics
from papertrading.domain.metrics.round_trips import RoundTrip
from papertrading.domain.models import Fill, Order

if TYPE_CHECKING:
    from papertrading.application.ports import RunStore

SORT_KEYS = (
    "created",
    "total_return",
    "sharpe",
    "sortino",
    "calmar",
    "max_drawdown",
    "profit_factor",
    "win_rate",
    "round_trips",
    "deflated_sharpe",
)
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MIN_COMPARE = 2
MAX_COMPARE = 10


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


def invalid_request(name: str, hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="invalid_request",
            message=f"Invalid '{name}'.",
            hint=hint,
            location=name,
        )
    )


def finite_decimal(name: str, value: object) -> Decimal:
    """A number from a REST or MCP input: refuses text, NaN and Infinity with a field error."""
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise invalid_request(name, f"{name} must be a number, got {value!r}") from None
    if not parsed.is_finite():
        raise invalid_request(name, f"{name} must be a finite number, got {value!r}")
    return parsed


def run_not_found(run_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="run_not_found",
            message=f"No run {run_id}.",
            hint="run ids look like r-1a2b3c4d; start one with run_backtest",
        )
    )


def interrupted_error() -> ErrorInfo:
    return ErrorInfo(
        code="run_interrupted",
        message="The app stopped during the run.",
        hint="run it again with run_backtest",
    )


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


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
    bar_magnifier: bool = False  # F23: decide ambiguous OCO pairs from the smaller candles
    seed: int = 0
    name: str | None = None
    strategy: str | None = None
    strategy_version: int | None = None
    market: str = "spot"  # F25: "spot" or "futures" (USDⓈ-M, Binance)
    leverage: int = 1  # F25: futures only, 1 to 125 and within the bracket of the position
    margin_mode: str = "ISOLATED"  # F25: ISOLATED or CROSS
    position_mode: str = "ONE_WAY"  # F25: ONE_WAY or HEDGE
    trigger_price_type: str = "LAST"  # F25: stop orders trigger on LAST or MARK price
    stop_on_liquidation: bool = False  # F26: a futures bot ends its run at a liquidation


@dataclass
class RunRecord:
    run_id: str
    request: BacktestRequest
    status: RunStatus = RunStatus.QUEUED
    kind: str = "backtest"  # "holdout" for the look made by validate_on_holdout
    source_run_id: str | None = None
    sweep_id: str | None = None  # the sweep (F22) that made this run, if any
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
    notices: list[Notice] = field(default_factory=list[Notice])
    error: ErrorInfo | None = None
    timings: dict[str, int] = field(default_factory=dict[str, int])
    futures: dict[str, Any] | None = None  # F25: brackets version, final positions, liquidations


class RunRegistry:
    """Runs of this process, kept in memory and saved to the store when one is given."""

    def __init__(
        self,
        new_id: Callable[[], str] | None = None,
        store: "RunStore | None" = None,
    ) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._new_id = new_id or _new_run_id
        self._store = store

    def create(self, request: BacktestRequest, queued_at: int) -> RunRecord:
        run_id = self._new_id()
        while run_id in self._runs:
            run_id = self._new_id()
        record = RunRecord(run_id=run_id, request=request, timings={"queued": queued_at})
        self._runs[run_id] = record
        return record

    def get(self, run_id: str) -> RunRecord | None:
        return self._runs.get(run_id)

    async def save(self, record: RunRecord) -> None:
        if self._store is not None:
            await asyncio.to_thread(self._store.save, record)

    async def find(self, run_id: str) -> RunRecord | None:
        record = self._runs.get(run_id)
        if record is not None or self._store is None:
            return record
        return await asyncio.to_thread(self._store.get, run_id)

    async def search(self, query: RunQuery) -> tuple[list[RunRow], int]:
        if self._store is None:
            return [], 0
        return await asyncio.to_thread(self._store.search, query)

    async def recover(self) -> int:
        """Mark runs left queued or running by a stopped app as failed. Returns how many."""
        if self._store is None:
            return 0
        return await asyncio.to_thread(self._store.mark_interrupted)


def _new_run_id() -> str:
    return f"r-{token_hex(4)}"


class ListRuns:
    def __init__(self, registry: RunRegistry) -> None:
        self._registry = registry

    async def execute(self, query: RunQuery) -> tuple[list[RunRow], int]:
        validate_query(query)
        return await self._registry.search(query)


def validate_query(query: RunQuery) -> None:
    if query.sort not in SORT_KEYS:
        raise invalid_request("sort", f"sort must be one of {', '.join(SORT_KEYS)}")
    if query.timeframe is not None and query.timeframe not in TIMEFRAME_MS:
        raise invalid_request("timeframe", f"timeframe must be one of {', '.join(TIMEFRAME_MS)}")
    if query.status is not None and query.status not in {s.value for s in RunStatus}:
        raise invalid_request("status", "status must be queued, running, done or failed")
    if not 1 <= query.limit <= MAX_LIMIT:
        raise invalid_request("limit", f"limit must be from 1 to {MAX_LIMIT}")
    if query.offset < 0:
        raise invalid_request("offset", "offset must be 0 or more")
    if query.min_round_trips is not None and query.min_round_trips < 0:
        raise invalid_request("min_round_trips", "min_round_trips must be 0 or more")


@dataclass(frozen=True)
class Comparison:
    records: list[RunRecord]
    differences: list[str]
    difference_items: list["Difference"]
    best_by_sharpe: str | None


class CompareRuns:
    def __init__(self, registry: RunRegistry) -> None:
        self._registry = registry

    async def execute(self, run_ids: Sequence[str]) -> Comparison:
        if not MIN_COMPARE <= len(run_ids) <= MAX_COMPARE:
            raise invalid_request(
                "run_ids", f"give {MIN_COMPARE} to {MAX_COMPARE} run ids to compare"
            )
        if len(set(run_ids)) != len(run_ids):
            raise invalid_request("run_ids", "each run id may appear only once")
        records: list[RunRecord] = []
        for run_id in run_ids:
            record = await self._registry.find(run_id)
            if record is None:
                raise run_not_found(run_id)
            records.append(record)
        return Comparison(
            records,
            differences(records),
            difference_items(records),
            best_by_sharpe(records),
        )


@dataclass(frozen=True)
class Difference:
    field: str
    values: dict[str, str]  # run id to the request's value, as text


DIFFERENCE_CHECKS: list[tuple[str, Callable[[BacktestRequest], object]]] = [
    ("code", lambda q: code_hash(q.code)),
    ("params", lambda q: json.dumps(dict(q.params), sort_keys=True, default=str)),
    ("period", lambda q: (q.start, q.end)),
    ("symbol", lambda q: q.symbol),
    ("timeframe", lambda q: q.timeframe),
    (
        "settings",
        lambda q: (q.initial_quote, q.slippage_bps, q.max_volume_pct, q.bar_magnifier, q.seed),
    ),
]


def difference_items(records: Sequence[RunRecord]) -> list[Difference]:
    """The request fields that differ across the runs, with each run's value for them."""
    found: list[Difference] = []
    for label, key in DIFFERENCE_CHECKS:
        if len({key(record.request) for record in records}) > 1:
            values = {record.run_id: _text(key(record.request)) for record in records}
            found.append(Difference(label, values))
    return found


def _text(value: object) -> str:
    return ", ".join(str(part) for part in value) if isinstance(value, tuple) else str(value)


def differences(records: Sequence[RunRecord]) -> list[str]:
    """Which parts of the requests are not the same across the runs."""
    return [item.field for item in difference_items(records)]


def best_by_sharpe(records: Sequence[RunRecord]) -> str | None:
    scored = [
        (record.metrics.sharpe, record.run_id)
        for record in records
        if record.metrics is not None and record.metrics.sharpe is not None
    ]
    if not scored:
        return None
    return max(scored, key=lambda item: item[0])[1]
