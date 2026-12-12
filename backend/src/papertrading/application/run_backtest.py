"""U5: run a strategy over stored candles, through the sandbox and the exchange engine."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from secrets import token_hex

from papertrading.application.futures_backtest import (
    check_futures_request,
    load_inputs,
    outcome,
)
from papertrading.application.guard import KIND_BACKTEST, KIND_HOLDOUT, GuardService
from papertrading.application.margin_backtest import (
    MARKET,
    check_margin_quote,
    check_margin_request,
    margin_terms,
)
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, SandboxPort, SandboxSession
from papertrading.application.runs import (
    BacktestRequest,
    RunRecord,
    RunRegistry,
    RunStatus,
    invalid_request,
)
from papertrading.domain.engine.magnifier import (
    complete_blocks,
    contiguous_blocks,
    smaller_timeframe,
)
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.brackets import BracketBook, default_bracket_book
from papertrading.domain.exchange.fees import BNB_PRICE_QUOTE, FeeSchedule
from papertrading.domain.exchange.margin import MarginTerms
from papertrading.domain.exchange.margin_rules import MarginRules, default_margin_rules
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.guard.warnings import Notice, run_notices
from papertrading.domain.market.calendar import days_per_year as asset_days_per_year
from papertrading.domain.market.calendar import periods_per_year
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
    if req.market == MARKET:
        error = check_margin_request(
            req.margin_mode,
            req.position_mode,
            req.trigger_price_type,
            req.bar_magnifier,
            TIMEFRAME_MS[req.timeframe],
        )
    else:
        error = check_futures_request(
            req.market,
            req.leverage,
            req.margin_mode,
            req.position_mode,
            req.trigger_price_type,
            req.bar_magnifier,
        )
    if error is not None:
        raise DomainError(error)


async def drive(
    session: SandboxSession,
    engine: Engine,
    bars: Sequence[Candle],
    logs: list[str],
    stop_on_liquidation: bool = False,
) -> int:
    """Step the session over the candles and return how many intents it sent. With
    stop_on_liquidation (F26 bots) the run ends at the candle of a liquidation: its open orders
    are cancelled and no more candles are fed."""
    sent = 0
    for candle in bars:
        view = engine.process(candle)
        if stop_on_liquidation and view.futures is not None and view.futures.liquidations:
            engine.cancel_open(candle)
            break
        intents, lines = await session.step(candle, view)
        sent += len(intents)
        if len(logs) < MAX_LOG_LINES:
            logs.extend(lines[: MAX_LOG_LINES - len(logs)])
        engine.submit(intents, candle)
    return sent


MAGNIFIER_PASSES = 4  # bar magnifier re-runs at most; see _simulate


class RunBacktest:
    def __init__(
        self,
        market: MarketDataService,
        sandbox: SandboxPort,
        registry: RunRegistry,
        clock: Callable[[], int],
        guard: GuardService | None = None,
        brackets: Callable[[], BracketBook] = default_bracket_book,
        margin_rules: Callable[[], MarginRules] = default_margin_rules,
    ) -> None:
        self._margin_rules = margin_rules
        self._market = market
        self._sandbox = sandbox
        self._registry = registry
        self._clock = clock
        self._guard = guard if guard is not None else GuardService(None, market, clock)
        self._brackets = brackets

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
        finished = False
        try:
            try:
                await body(record)
                record.status = RunStatus.DONE
            except DomainError as exc:
                record.status = RunStatus.FAILED
                record.error = exc.info
            except Exception as exc:  # a bug must not leave the run stuck in "running"
                record.status = RunStatus.FAILED
                record.error = _internal_error(exc)
            try:
                self._score(record)
            except Exception as exc:  # scoring is part of the run: it must end in done or failed
                record.status = RunStatus.FAILED
                record.error = _internal_error(exc)
            finished = True
        finally:
            # Also when the task is cancelled or stops with a BaseException: the run must never
            # be left in "running" with nothing running it.
            if not finished:
                record.status = RunStatus.FAILED
                record.error = ErrorInfo(
                    code="interrupted",
                    message="the run stopped before it finished",
                    hint="start the run again",
                )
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
        balances = {info.quote_asset: req.initial_quote, info.base_asset: Decimal(0)}
        margin = None
        if req.market == MARKET:
            margin = self._margin(req, info)
        futures = None
        if req.market == "futures":
            futures = await load_inputs(
                self._market,
                self._brackets(),
                req.symbol,
                req.timeframe,
                req.start,
                req.end,
                warm_start,
                loaded.fingerprint,
                req.leverage,
                req.margin_mode,
                req.position_mode,
                req.trigger_price_type,
            )
            record.fingerprint = futures.fingerprint
            record.futures = {"bracket_digest": futures.digest}
            if futures.mark_gaps:
                record.notices.append(
                    Notice(
                        "mark_gaps",
                        f"{futures.mark_gaps} gap(s) in the stored mark price candles",
                        {"count": futures.mark_gaps},
                    )
                )
        bnb_closes = self._bnb_closes(req, info.quote_asset, fees, warm_start)
        if _bnb_wanted(req, info.quote_asset, fees) and not bnb_closes:
            record.notices.append(
                Notice(
                    "bnb_unavailable",
                    "BNB fees: no BNBUSDT candles are stored for this run, so the fees were "
                    "paid in the received asset",
                )
            )
        settings = BacktestSettings(
            symbol=req.symbol,
            initial_balances=balances,
            fees=fees,
            slippage_bps=req.slippage_bps,
            max_volume_pct=req.max_volume_pct,
            futures=None if futures is None else futures.run,
            margin=margin,
            bnb_closes=bnb_closes or None,
        )
        if req.bar_magnifier and smaller_timeframe(req.timeframe) is None:
            record.notices.append(
                Notice(
                    "magnifier_unavailable",
                    "bar magnifier: 1m candles have no smaller timeframe, so nothing changed",
                )
            )
        await self._simulate(record, req, info, symbols, settings, bars, history)

    def _margin(self, req: BacktestRequest, info: SymbolInfo) -> MarginTerms:
        """F28: the spot margin account of a margin run, with the rules of the live account."""
        error = check_margin_quote(info.quote_asset)
        if error is not None:
            raise DomainError(error)
        return margin_terms(self._margin_rules(), req.margin_mode, req.leverage, req.symbol)

    def _bnb_closes(
        self, req: BacktestRequest, quote: str, fees: FeeSchedule, warm_start: int
    ) -> dict[int, Decimal]:
        """The BNBUSDT closes of the stored candles, when the run pays fees in BNB (F26). Only
        stored candles are read: a run downloads nothing for BNB."""
        if not _bnb_wanted(req, quote, fees):
            return {}
        loaded = self._market.load("BNBUSDT", req.timeframe, warm_start, req.end)
        return {c.t: Decimal(str(c.c)) for c in loaded.candles}

    async def _simulate(
        self,
        record: RunRecord,
        req: BacktestRequest,
        info: SymbolInfo,
        symbols: Mapping[str, SymbolInfo],
        settings: BacktestSettings,
        bars: Sequence[Candle],
        history: Sequence[Candle],
    ) -> None:
        """Run the strategy over the bars. With the bar magnifier (F23) a first pass finds the
        ambiguous candles; their smaller candles are loaded, and the run is repeated with them.
        A resolved candle can change later fills and so make a new candle ambiguous: the run is
        repeated while new ones appear, at most MAGNIFIER_PASSES times; those still unseen at
        the last pass count as magnifier_missing."""
        engine = Engine(settings, symbols)
        try:
            await self._pass(req, info, engine, bars, history, record.logs)
            small = smaller_timeframe(req.timeframe)
            if req.bar_magnifier and small is not None:
                candles: dict[int, tuple[Candle, ...]] = {}
                fetched: set[int] = set()
                for _ in range(MAGNIFIER_PASSES):
                    new = sorted(set(engine.matcher.ambiguous_times) - fetched)
                    if not new:
                        break
                    candles.update(await self._small_candles(req.symbol, req.timeframe, small, new))
                    fetched.update(new)
                    record.logs.clear()
                    engine = Engine(settings, symbols, candles)
                    await self._pass(req, info, engine, bars, history, record.logs)
        finally:
            collect_run(record, engine, bars, info)

    async def _pass(
        self,
        req: BacktestRequest,
        info: SymbolInfo,
        engine: Engine,
        bars: Sequence[Candle],
        history: Sequence[Candle],
        logs: list[str],
    ) -> None:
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
            await drive(session, engine, bars, logs, req.stop_on_liquidation)
        finally:
            await session.close()

    async def _small_candles(
        self, symbol: str, timeframe: str, small: str, times: Sequence[int]
    ) -> dict[int, tuple[Candle, ...]]:
        """The smaller candles of the ambiguous candles only: one ranged download per contiguous
        block (cached by the market data service), then the complete ones by run candle."""
        step = TIMEFRAME_MS[timeframe]
        loaded: list[Candle] = []
        for start, end in contiguous_blocks(times, step):
            await self._market.download(symbol, small, start, end)
            loaded.extend(self._market.load(symbol, small, start, end).candles)
        return complete_blocks(loaded, times, step, TIMEFRAME_MS[small])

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


def _internal_error(exc: Exception) -> ErrorInfo:
    return ErrorInfo(
        code="internal_error",
        message=f"{type(exc).__name__}: {exc}",
        hint="the server log has the traceback",
    )


def collect_run(
    record: RunRecord, engine: Engine, bars: Sequence[Candle], info: SymbolInfo
) -> None:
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
        metrics = compute_metrics(
            MetricsInput(
                equity=[(point.time, float(point.equity)) for point in equity],
                candles=processed,
                fills=fills,
                initial_equity=float(req.initial_quote),
                periods_per_year=periods_per_year(info.asset_class, req.timeframe, step),
                days_per_year=asset_days_per_year(info.asset_class),
                base_asset=info.base_asset,
                quote_asset=info.quote_asset,
                dust_qty=float(info.lot_size.step_size),
            )
        )
        record.metrics = replace(metrics, **_magnifier_counts(engine), **_futures_counts(engine))
    if engine.futures_account is not None:
        digest = str((record.futures or {}).get("bracket_digest", ""))
        last = processed[-1] if processed else None
        record.futures = outcome(engine, req.symbol, last, digest)
    magnifier_on = req.bar_magnifier and smaller_timeframe(req.timeframe) is not None
    record.notices.extend(_operational(engine, open_rt is not None, magnifier_on))


def _futures_counts(engine: Engine) -> dict[str, float | int]:
    account = engine.futures_account
    if account is None:
        return {}
    return {
        "funding_paid": float(engine.funding_paid),
        "funding_received": float(engine.funding_received),
        "liquidations": len(account.liquidations),
        "max_leverage_used": float(engine.max_leverage_used),
    }


def _magnifier_counts(engine: Engine) -> dict[str, int]:
    matcher = engine.matcher
    return {
        "ambiguous_candles": matcher.ambiguous_candles,
        "magnifier_resolved": matcher.magnifier_resolved,
        "magnifier_missing": matcher.magnifier_missing,
        "magnifier_still_ambiguous": matcher.magnifier_still_ambiguous,
    }


def _bnb_wanted(req: BacktestRequest, quote: str, fees: FeeSchedule) -> bool:
    """A spot run with BNB fees on, on a symbol priced with BNBUSDT."""
    return fees.use_bnb and quote == BNB_PRICE_QUOTE and req.market != "futures"


def _operational(engine: Engine, position_open: bool, magnifier_on: bool) -> list[Notice]:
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
        found.append(_ambiguity_notice(engine, magnifier_on))
    if position_open:
        found.append(
            Notice("position_open", "a position is still open at the end; its P&L is unrealized")
        )
    return found


def _ambiguity_notice(engine: Engine, magnifier_on: bool) -> Notice:
    m = engine.matcher
    counts = _magnifier_counts(engine)
    if not magnifier_on:
        message = (
            f"bar magnifier off: {m.ambiguous_candles} ambiguous candle(s) "
            "assumed the worse outcome"
        )
        return Notice("ambiguous_candles", message, dict(counts))
    message = (
        f"bar magnifier on: {m.ambiguous_candles} ambiguous candle(s); "
        f"{m.magnifier_resolved} decided from smaller candles, "
        f"{m.magnifier_missing} without them (worse outcome), "
        f"{m.magnifier_still_ambiguous} still ambiguous (worse outcome)"
    )
    return Notice("ambiguous_candles", message, dict(counts))
