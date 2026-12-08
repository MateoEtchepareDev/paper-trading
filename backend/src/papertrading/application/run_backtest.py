"""U5: run a strategy over stored candles, through the sandbox and the exchange engine."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from decimal import Decimal
from secrets import token_hex

from papertrading.application.guard import KIND_BACKTEST, KIND_HOLDOUT, GuardService
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, SandboxPort, SandboxSession
from papertrading.application.runs import (
    BacktestRequest,
    RunRecord,
    RunRegistry,
    RunStatus,
    invalid_request,
)
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.guard.warnings import Notice, run_notices
from papertrading.domain.metrics.report import MetricsInput, compute_metrics
from papertrading.domain.metrics.returns import period_returns
from papertrading.domain.metrics.round_trips import Assets, build_round_trips
from papertrading.domain.metrics.significance import deflated_sharpe
from papertrading.domain.models import Candle

WARMUP_CANDLES = 500
KIND_BASELINE = "baseline"  # an agent report's comparison: not in the history, not an attempt
DAYS_PER_YEAR = 365.0
DAY_MS = 86_400_000
MAX_LOG_LINES = 1000


def check_request(req: BacktestRequest) -> None:
    if req.timeframe not in TIMEFRAME_MS:
        raise invalid_request("timeframe", f"timeframe must be one of {', '.join(TIMEFRAME_MS)}")
    if req.start < 0 or req.start >= req.end:
        raise invalid_request("start", "start must be before end (ms since the epoch, UTC)")
    if req.initial_quote <= 0:
        raise invalid_request("initial_quote", "initial_quote must be greater than 0")


async def drive(
    session: SandboxSession,
    engine: Engine,
    bars: Sequence[Candle],
    logs: list[str],
) -> int:
    """Step the session over the candles and return how many intents it sent."""
    sent = 0
    for candle in bars:
        view = engine.process(candle)
        intents, lines = await session.step(candle, view)
        sent += len(intents)
        if len(logs) < MAX_LOG_LINES:
            logs.extend(lines[: MAX_LOG_LINES - len(logs)])
        engine.submit(intents, candle)
    return sent


class RunBacktest:
    def __init__(
        self,
        market: MarketDataService,
        sandbox: SandboxPort,
        registry: RunRegistry,
        clock: Callable[[], int],
        guard: GuardService | None = None,
    ) -> None:
        self._market = market
        self._sandbox = sandbox
        self._registry = registry
        self._clock = clock
        self._guard = guard if guard is not None else GuardService(None, market, clock)

    async def start(self, req: BacktestRequest, sweep_id: str | None = None) -> RunRecord:
        """Validate the request, clip it to the holdout, and register a queued run."""
        return await self.start_multi(req, [req.symbol], sweep_id)

    async def start_multi(
        self, req: BacktestRequest, symbols: Sequence[str], sweep_id: str | None = None
    ) -> RunRecord:
        """As start, for a run over several symbols (F21 Rebalancing). Every symbol's frozen
        holdout cutoff clips the period, so the earliest cutoff wins."""
        check_request(req)
        for symbol in symbols:
            await self._market.symbol_info(symbol)
        clipped, notes = req, []
        for symbol in symbols:
            candidate, note = await self._guard.guard_request(replace(req, symbol=symbol))
            clipped = replace(clipped, end=min(clipped.end, candidate.end))
            if note is not None:
                notes.append(note)
        return await self._queue(clipped, KIND_BACKTEST, None, "; ".join(notes) or None, sweep_id)

    async def start_holdout(self, req: BacktestRequest, source_run_id: str) -> RunRecord:
        """Register the look made by validate_on_holdout. The caller picks the holdout period."""
        check_request(req)
        await self._market.symbol_info(req.symbol)
        return await self._queue(req, KIND_HOLDOUT, source_run_id, None)

    async def _queue(
        self,
        req: BacktestRequest,
        kind: str,
        source_run_id: str | None,
        note: str | None,
        sweep_id: str | None = None,
    ) -> RunRecord:
        record = self._registry.create(req, self._clock())
        record.kind = kind
        record.sweep_id = sweep_id
        record.source_run_id = source_run_id
        if note is not None:
            record.notices.append(Notice("end_clipped", note))
        await self._registry.save(record)
        return record

    async def execute(self, req: BacktestRequest) -> RunRecord:
        return await self.run(await self.start(req))

    async def baseline(self, req: BacktestRequest) -> RunRecord:
        """Backtest a strategy for an agent's report (F34). The same engine and metrics as `run`,
        but the run is not saved, not listed in the history and not counted as an attempt."""
        check_request(req)
        await self._market.symbol_info(req.symbol)
        record = RunRecord(run_id=f"baseline-{token_hex(4)}", request=req, kind=KIND_BASELINE)
        record.status = RunStatus.RUNNING
        try:
            await self._execute(record)
            record.status = RunStatus.DONE
        except DomainError as exc:
            record.status = RunStatus.FAILED
            record.error = exc.info
        return record

    async def run(self, record: RunRecord) -> RunRecord:
        return await self.run_with(record, self._execute)

    async def run_with(
        self, record: RunRecord, body: Callable[[RunRecord], Awaitable[None]]
    ) -> RunRecord:
        """Run `body` as the run's work, with the same status, errors, attempt count and save as
        `run`. The body fills the record's candles, fills, equity and metrics."""
        record.status = RunStatus.RUNNING
        record.timings["started"] = self._clock()
        await self._registry.save(record)
        try:
            await body(record)
            record.status = RunStatus.DONE
        except DomainError as exc:
            record.status = RunStatus.FAILED
            record.error = exc.info
        except Exception as exc:  # a bug must not leave the run stuck in "running"
            record.status = RunStatus.FAILED
            record.error = ErrorInfo(
                code="internal_error",
                message=f"{type(exc).__name__}: {exc}",
                hint="the server log has the traceback",
            )
        self._score(record)
        record.timings["finished"] = self._clock()
        await self._registry.save(record)
        return record

    async def _execute(self, record: RunRecord) -> None:
        req = record.request
        info = await self._market.symbol_info(req.symbol)
        record.quote_asset = info.quote_asset
        symbols = await self._market.symbols()
        fees = (await self._market.fees()).get(req.symbol, FeeSchedule())
        step = TIMEFRAME_MS[req.timeframe]
        warm_start = req.start - WARMUP_CANDLES * step
        report = await self._market.download(req.symbol, req.timeframe, warm_start, req.end)
        loaded = self._market.load(req.symbol, req.timeframe, warm_start, req.end)
        record.fingerprint = loaded.fingerprint
        record.gaps = loaded.gaps
        record.notices.extend(Notice("download_warning", text) for text in report.warnings)
        if loaded.gaps:
            record.notices.append(
                Notice(
                    "gaps",
                    f"{len(loaded.gaps)} gap(s) in the stored candles",
                    {"count": len(loaded.gaps)},
                )
            )
        bars = [c for c in loaded.candles if req.start <= c.t < req.end]
        history = [c for c in loaded.candles if c.t < req.start]
        record.bars = len(bars)
        if not bars:
            raise DomainError(
                ErrorInfo(
                    code="no_data",
                    message="No candles are stored for this period.",
                    hint=f"call download_data for {req.symbol} {req.timeframe} first, "
                    "or check the dates",
                    location="start",
                )
            )
        settings = BacktestSettings(
            symbol=req.symbol,
            initial_balances={info.quote_asset: req.initial_quote, info.base_asset: Decimal(0)},
            fees=fees,
            slippage_bps=req.slippage_bps,
            max_volume_pct=req.max_volume_pct,
        )
        engine = Engine(settings, symbols)
        session = await self._sandbox.open(req.code, req.params, info, req.seed, history, {})
        try:
            if session.warmup > 0:
                raise DomainError(
                    ErrorInfo(
                        code="not_enough_history",
                        message="The strategy needs more candles before the start date.",
                        hint=f"it needs {session.warmup} more; move start later",
                        location="start",
                    )
                )
            await drive(session, engine, bars, record.logs)
        finally:
            await session.close()
            _collect(record, engine, bars, info)

    def _score(self, record: RunRecord) -> None:
        """Count the attempt, add the deflated Sharpe, and set the warnings (F12)."""
        if record.kind == KIND_BACKTEST and record.bars > 0:
            sharpe = None if record.metrics is None else record.metrics.sharpe_per_period
            counted = self._guard.register_attempt(record.request, record.run_id, sharpe)
            if counted is not None and record.metrics is not None:
                count, sharpes = counted
                returns = period_returns([float(point.equity) for point in record.equity_curve])
                record.metrics = replace(
                    record.metrics,
                    attempts=count,
                    deflated_sharpe=deflated_sharpe(returns, sharpes, count),
                )
        record.notices = run_notices(
            record.metrics, self._guard.holdout_state(record), record.notices
        )
        record.warnings = [notice.message for notice in record.notices]


def _collect(record: RunRecord, engine: Engine, bars: Sequence[Candle], info: SymbolInfo) -> None:
    """Store whatever the engine produced, also after a failure, so partial results survive."""
    req = record.request
    equity = engine.equity_curve
    processed = list(bars[: len(equity)])
    fills = engine.account.fills()
    closed, open_rt = build_round_trips(
        fills,
        [c.t for c in processed],
        None,
        Assets(info.base_asset, info.quote_asset),
        float(info.lot_size.step_size),
    )
    record.equity_curve = equity
    record.orders = sorted(
        [*engine.account.history(), *engine.account.open_orders()],
        key=lambda order: order.order_id,
    )
    record.fills = fills
    record.rejected = engine.rejected
    record.round_trips = closed
    if processed:
        step = TIMEFRAME_MS[req.timeframe]
        record.metrics = compute_metrics(
            MetricsInput(
                equity=[(point.time, float(point.equity)) for point in equity],
                candles=processed,
                fills=fills,
                initial_equity=float(req.initial_quote),
                periods_per_year=DAYS_PER_YEAR * DAY_MS / step,
                days_per_year=DAYS_PER_YEAR,
                base_asset=info.base_asset,
                quote_asset=info.quote_asset,
                dust_qty=float(info.lot_size.step_size),
            )
        )
    record.notices.extend(_operational(engine, open_rt is not None))


def _operational(engine: Engine, position_open: bool) -> list[Notice]:
    found: list[Notice] = []
    if engine.rejected:
        first = engine.rejected[0]
        found.append(
            Notice(
                "orders_rejected",
                f"{len(engine.rejected)} order(s) rejected; first: {first.code}: {first.message}",
                {"count": len(engine.rejected), "first_code": str(first.code)},
            )
        )
    if engine.matcher.ambiguous_candles:
        found.append(
            Notice(
                "ambiguous_candles",
                f"{engine.matcher.ambiguous_candles} ambiguous candle(s): the order of fills "
                "inside them is assumed",
                {"count": engine.matcher.ambiguous_candles},
            )
        )
    if position_open:
        found.append(
            Notice("position_open", "a position is still open at the end; its P&L is unrealized")
        )
    return found
