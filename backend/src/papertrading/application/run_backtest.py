"""U5: run a strategy over stored candles, through the sandbox and the exchange engine."""

from collections.abc import Callable, Sequence
from decimal import Decimal

from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, SandboxPort, SandboxSession
from papertrading.application.runs import BacktestRequest, RunRecord, RunRegistry, RunStatus
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.metrics.report import MetricsInput, compute_metrics
from papertrading.domain.metrics.round_trips import Assets, build_round_trips
from papertrading.domain.models import Candle

WARMUP_CANDLES = 500
DAYS_PER_YEAR = 365.0
DAY_MS = 86_400_000
MIN_ROUND_TRIPS = 30
MAX_LOG_LINES = 1000
UNSEEN_DATA_WARNING = "not validated on unseen data; the result may not hold on new data"


def invalid_request(name: str, hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="invalid_request",
            message=f"Invalid '{name}'.",
            hint=hint,
            location=name,
        )
    )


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
    ) -> None:
        self._market = market
        self._sandbox = sandbox
        self._registry = registry
        self._clock = clock

    async def start(self, req: BacktestRequest) -> RunRecord:
        """Validate the request and register a queued run. Raises DomainError for bad input."""
        check_request(req)
        await self._market.symbol_info(req.symbol)
        return self._registry.create(req, self._clock())

    async def execute(self, req: BacktestRequest) -> RunRecord:
        return await self.run(await self.start(req))

    async def run(self, record: RunRecord) -> RunRecord:
        record.status = RunStatus.RUNNING
        record.timings["started"] = self._clock()
        try:
            await self._execute(record)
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
        record.timings["finished"] = self._clock()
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
        record.warnings.extend(report.warnings)
        if loaded.gaps:
            record.warnings.append(f"{len(loaded.gaps)} gap(s) in the stored candles")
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
    record.warnings.extend(_warnings(len(closed), open_rt is not None, engine))


def _warnings(closed_count: int, position_open: bool, engine: Engine) -> list[str]:
    found: list[str] = []
    if closed_count < MIN_ROUND_TRIPS:
        found.append(
            f"only {closed_count} round trip(s); fewer than {MIN_ROUND_TRIPS} is weak evidence"
        )
    if engine.rejected:
        first = engine.rejected[0]
        found.append(
            f"{len(engine.rejected)} order(s) rejected; first: {first.code}: {first.message}"
        )
    if engine.matcher.ambiguous_candles:
        found.append(
            f"{engine.matcher.ambiguous_candles} ambiguous candle(s): the order of fills "
            "inside them is assumed"
        )
    if position_open:
        found.append("a position is still open at the end; its P&L is unrealized")
    found.append(UNSEEN_DATA_WARNING)
    return found
