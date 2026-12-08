"""Agent evaluation (F34): decision outcomes, the session report, its baselines, and the compare of
the three modes. Reads only, apart from filling outcomes that have come due.

Outcomes come from stored candles, and from the exchange's closed candles for the ones not stored.
A value that is due but has no candle is recorded as missing, never guessed.
"""

import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from papertrading.application.live_control import LiveControl, RunView
from papertrading.application.ports import (
    TIMEFRAME_MS,
    AgentRecord,
    AgentStore,
    ClosedCandleSource,
    DecisionRecord,
)
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import (
    BacktestRequest,
    RunQuery,
    RunRow,
    invalid_request,
)
from papertrading.application.strategies import StrategyService
from papertrading.domain.agent.evaluation import (
    BUCKETS,
    HORIZON_1H_MS,
    HORIZON_4H_MS,
    CurveMetrics,
    Outcome,
    Rate,
    bucket_of,
    buy_and_hold,
    curve_metrics,
    daily_noise_pct,
    direction_of,
    fills_pnl,
    floor_to,
    hit,
    move_pct,
    rate_of,
    sign_test,
    warnings,
)
from papertrading.domain.agent.journal import NON_DECISIONS
from papertrading.domain.agent.session import KIND_SUPERVISE
from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.metrics.round_trips import Assets
from papertrading.domain.models import Candle, Fill, Order, Side

log = logging.getLogger(__name__)

ZERO = Decimal(0)
PRICE_TIMEFRAME = (
    "1m"  # outcomes and marks read one-minute closes, whatever the session's timeframe
)
COMPARE_LIMIT = 1000
RUN_LIMIT = 1000
HISTORY_LIMIT = 1000


class ReportMarket(Protocol):
    """The stored candles, the symbol rules and the fees (MarketDataService has all three)."""

    def read_stored(self, symbol: str, timeframe: str, start: int, end: int) -> list[Candle]: ...

    async def symbol_info(self, symbol: str) -> SymbolInfo: ...

    async def fees(self) -> dict[str, FeeSchedule]: ...


@dataclass(frozen=True, slots=True)
class _Curve:
    """The forward equity of one session or run, with its buy-and-hold and noise."""

    metrics: CurveMetrics
    points: list[EquityPoint]
    start_value: Decimal
    buy_and_hold_pct: float | None
    buy_and_hold_final: Decimal | None
    excess_pct: float | None
    noise_pct: float | None


class RunIndex(Protocol):
    """The saved backtests, searched for the compare (RunRegistry has it)."""

    async def search(self, query: RunQuery) -> tuple[list[RunRow], int]: ...


def _not_found(agent_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="agent_not_found",
            message=f"No agent session {agent_id}.",
            hint="list the sessions with get_agent",
            location="agent_id",
        )
    )


def _rate(rate: Rate) -> dict[str, Any]:
    return {"hits": rate.hits, "count": rate.count, "pct": rate.pct}


def _settled(value: Decimal | None, name: str, missing: set[str]) -> bool:
    return value is not None or name in missing


class AgentReports:
    def __init__(
        self,
        store: AgentStore,
        market: ReportMarket,
        source: ClosedCandleSource,
        live: LiveControl | None,
        backtests: RunBacktest,
        strategies: StrategyService,
        registry: RunIndex,
        clock: Callable[[], int],
    ) -> None:
        self._store = store
        self._market = market
        self._source = source
        self._live = live
        self._backtests = backtests
        self._strategies = strategies
        self._registry = registry
        self._clock = clock

    # Outcomes

    async def fill_all(self) -> None:
        """Every session with an outcome not final. Runs on each poll tick."""
        now = self._clock()
        for agent_id in self._store.pending_outcomes():
            try:
                await self.fill(agent_id, now)
            except Exception:  # a failed fill is retried at the next tick
                log.exception("the outcomes of %s could not be filled", agent_id)

    async def fill(self, agent_id: str, now: int) -> int:
        """Settle the outcomes that have come due. Returns how many decisions were written."""
        record = self._found(agent_id)
        orders = {o.order_id: o for o in record.state.account.orders}
        updates: list[tuple[int, Outcome]] = []
        for decision in self._store.all_decisions(agent_id):
            previous = decision.outcome or Outcome()
            if previous.final:
                continue
            outcome = await self._settle(record, decision, orders, now)
            if outcome != previous:
                updates.append((decision.decision_id, outcome))
        if updates:
            self._store.set_outcomes(agent_id, updates)
        return len(updates)

    async def _settle(
        self, record: AgentRecord, decision: DecisionRecord, orders: Mapping[int, Order], now: int
    ) -> Outcome:
        if decision.action in NON_DECISIONS:
            return Outcome(final=True)
        config = record.config
        previous = decision.outcome or Outcome()
        placed = [orders[i] for i in decision.orders_placed if i in orders]
        cancelled = [orders[i] for i in decision.orders_cancelled if i in orders]
        children = await self._children(decision)
        symbol = _symbol_of(record, placed, cancelled, children)
        placed_net = sum((o.orig_qty if o.side is Side.BUY else -o.orig_qty for o in placed), ZERO)
        direction = direction_of(
            decision.action, config.kind, placed_net, [o.side for o in cancelled]
        )
        missing = set(previous.missing)
        move_1h, move_4h, pnl = previous.move_1h, previous.move_4h, previous.pnl
        when = decision.time
        step = TIMEFRAME_MS[PRICE_TIMEFRAME]
        if move_1h is None and "move_1h" not in missing and now >= when + HORIZON_1H_MS:
            move_1h = await self._move(symbol, when, HORIZON_1H_MS)
            if move_1h is None:
                missing.add("move_1h")
        if move_4h is None and "move_4h" not in missing and now >= when + HORIZON_4H_MS:
            move_4h = await self._move(symbol, when, HORIZON_4H_MS)
            if move_4h is None:
                missing.add("move_4h")
        mark_at = when + HORIZON_4H_MS
        if record.state.ended is not None:
            mark_at = min(mark_at, record.state.ended)
        if pnl is None and "pnl" not in missing and now >= mark_at:
            pnl = await self._pnl(record, placed, children, floor_to(mark_at, step))
            if pnl is None:
                missing.add("pnl")
        final = all(
            (
                _settled(pnl, "pnl", missing),
                _settled(move_1h, "move_1h", missing),
                _settled(move_4h, "move_4h", missing),
            )
        )
        return Outcome(
            pnl=pnl,
            move_1h=move_1h,
            move_4h=move_4h,
            direction=direction,
            hit_1h=None if move_1h is None else hit(direction, move_1h),
            hit_4h=None if move_4h is None else hit(direction, move_4h),
            final=final,
            missing=frozenset(missing),
        )

    async def _move(self, symbol: str, when: int, horizon: int) -> Decimal | None:
        step = TIMEFRAME_MS[PRICE_TIMEFRAME]
        base = await self._close(symbol, PRICE_TIMEFRAME, floor_to(when, step))
        target = await self._close(symbol, PRICE_TIMEFRAME, floor_to(when + horizon, step))
        if base is None or target is None or base == 0:
            return None
        return move_pct(base, target)

    async def _pnl(
        self,
        record: AgentRecord,
        placed: Sequence[Order],
        children: Sequence[RunView],
        mark_time: int,
    ) -> Decimal | None:
        """The P&L of the fills the decision placed, and of the children it started."""
        total = ZERO
        ids = {o.order_id for o in placed}
        own = [f for f in record.state.account.fills if f.order_id in ids]
        if own:
            found = await self._fills_pnl(
                own, await self._assets_for({f.symbol for f in own}), mark_time
            )
            if found is None:
                return None
            total += found
        for view in children:
            if not view.fills:
                continue
            config = view.record.config
            assets = {config.symbol: Assets(config.base_asset, config.quote_asset)}
            found = await self._fills_pnl(view.fills, assets, mark_time)
            if found is None:
                return None
            total += found
        return total

    async def _fills_pnl(
        self,
        fills: Sequence[Fill],
        assets: Mapping[str, Assets],
        mark_time: int,
    ) -> Decimal | None:
        step = TIMEFRAME_MS[PRICE_TIMEFRAME]
        total = ZERO
        for symbol, pair in assets.items():
            own = [f for f in fills if f.symbol == symbol]
            if not own:
                continue
            mark = await self._close(symbol, PRICE_TIMEFRAME, floor_to(mark_time, step))
            if mark is None:
                return None
            total += fills_pnl(own, pair.base or "", pair.quote or "", mark)
        return total

    async def _children(self, decision: DecisionRecord) -> list[RunView]:
        views: list[RunView] = []
        if self._live is None:
            return views
        for run_id in decision.children:
            try:
                views.append(await self._live.view(run_id))
            except DomainError:
                continue
        return views

    async def _close(self, symbol: str, timeframe: str, when: int) -> Decimal | None:
        """The close of the candle that closed at `when`: stored first, else fetched once it is
        closed. None when the exchange has no such candle."""
        step = TIMEFRAME_MS[timeframe]
        opened = when - step
        for candle in self._market.read_stored(symbol, timeframe, opened, when):
            if candle.t == opened:
                return Decimal(str(candle.c))
        now = self._clock()
        for candle in await self._source.fetch_candles(symbol, timeframe, opened, when):
            if candle.t == opened and candle.t + step <= now:
                return Decimal(str(candle.c))
        return None

    async def _assets_for(self, symbols: Sequence[str] | set[str]) -> dict[str, Assets]:
        found: dict[str, Assets] = {}
        for symbol in sorted(symbols):
            info = await self._market.symbol_info(symbol)
            found[symbol] = Assets(info.base_asset, info.quote_asset)
        return found

    # Curves and baselines

    async def _buy_and_hold(
        self, symbols: Sequence[str], budget: Decimal, timeframe: str, start: int, end: int
    ) -> tuple[float, Decimal] | None:
        step = TIMEFRAME_MS[timeframe]
        fees = await self._market.fees()
        pairs: list[tuple[Decimal, Decimal]] = []
        taker: list[Decimal] = []
        for symbol in symbols:
            first = await self._close(symbol, timeframe, floor_to(start, step))
            last = await self._close(symbol, timeframe, floor_to(end, step))
            if first is None or last is None or first == 0:
                return None
            pairs.append((first, last))
            taker.append(fees.get(symbol, FeeSchedule()).taker)
        final = buy_and_hold(budget, taker, pairs)
        return float((final / budget - 1) * 100), final

    async def _curve(
        self,
        points: list[EquityPoint],
        fills: Sequence[Fill],
        assets: Mapping[str, Assets],
        start_value: Decimal,
        timeframe: str,
        symbols: Sequence[str],
        created: int,
        end: int,
        scored: int | None,
        missing: int,
    ) -> tuple[_Curve, list[str]]:
        step = TIMEFRAME_MS[timeframe]
        metrics = curve_metrics(points, fills, start_value, step, assets)
        bh = await self._buy_and_hold(symbols, start_value, PRICE_TIMEFRAME, created, end)
        excess = None
        if bh is not None and metrics.total_return_pct is not None:
            excess = metrics.total_return_pct - bh[0]
        noise = daily_noise_pct(points)
        notes = warnings(scored, metrics.days, excess, noise, missing)
        curve = _Curve(
            metrics=metrics,
            points=points,
            start_value=start_value,
            buy_and_hold_pct=None if bh is None else bh[0],
            buy_and_hold_final=None if bh is None else bh[1],
            excess_pct=excess,
            noise_pct=noise,
        )
        return curve, notes

    async def _agent_curve(
        self, record: AgentRecord, end: int, scored: int | None, missing: int
    ) -> tuple[_Curve, list[str]]:
        config = record.config
        fills = list(record.state.account.fills)
        assets = await self._assets_for(config.symbols)
        if config.kind == KIND_SUPERVISE and self._live is not None:
            for view in await self._live.children(config.agent_id):
                fills.extend(view.fills)
                child = view.record.config
                assets[child.symbol] = Assets(child.base_asset, child.quote_asset)
        return await self._curve(
            self._store.equity(config.agent_id),
            fills,
            assets,
            config.start_value,
            config.timeframe,
            config.symbols,
            config.created,
            end,
            scored,
            missing,
        )

    # Reports

    async def report(self, agent_id: str, baseline: str | None = None) -> dict[str, Any]:
        """One session's report: forward metrics, decisions, baselines, significance, cost and
        warnings. `baseline` is a saved strategy ("name" or "name@version") run over the period."""
        now = self._clock()
        await self.fill(agent_id, now)
        record = self._found(agent_id)
        config = record.config
        end = record.state.ended if record.state.ended is not None else now
        decisions = self._store.all_decisions(agent_id)
        acted = [d for d in decisions if d.action not in NON_DECISIONS]
        flags_4h = [
            bool(d.outcome.hit_4h) for d in acted if d.outcome and d.outcome.hit_4h is not None
        ]
        missing = sum(1 for d in acted if d.outcome and d.outcome.missing)
        curve, notes = await self._agent_curve(record, end, len(flags_4h), missing)
        strategy = None
        if baseline is not None:
            strategy = await self._strategy_block(record, baseline, end, curve)
        return {
            "agent_id": config.agent_id,
            "kind": config.kind,
            "status": record.state.status,
            "symbols": list(config.symbols),
            "timeframe": config.timeframe,
            "period": {"start": config.created, "end": end, "days": curve.metrics.days},
            "budget": str(config.budget),
            "equity": {
                "start": str(config.start_value),
                "last": None if not curve.points else str(curve.points[-1].equity),
            },
            "forward": _forward(curve),
            "decisions": _decision_block(decisions),
            "baselines": {
                "buy_and_hold": None
                if curve.buy_and_hold_final is None
                else {
                    "return_pct": curve.buy_and_hold_pct,
                    "final": str(curve.buy_and_hold_final),
                },
                "strategy": strategy,
            },
            "significance": {
                "hits": sum(flags_4h),
                "trials": len(flags_4h),
                "sign_test_p": sign_test([bool(f) for f in flags_4h]),
                "excess_pct": curve.excess_pct,
                "noise_pct": curve.noise_pct,
                "inside_noise": None
                if curve.excess_pct is None or curve.noise_pct is None
                else abs(curve.excess_pct) < curve.noise_pct,
            },
            "cost": _cost_block(decisions),
            "warnings": notes,
        }

    async def _strategy_block(
        self, record: AgentRecord, ref: str, end: int, curve: _Curve
    ) -> dict[str, Any]:
        resolved = await self._strategies.resolve(ref)
        config = record.config
        name = f"{resolved.name}@{resolved.version}"
        run = await self._backtests.baseline(
            BacktestRequest(
                code=resolved.code,
                symbol=config.symbols[0],
                timeframe=config.timeframe,
                start=config.created,
                end=end,
                initial_quote=config.budget,
                strategy=resolved.name,
                strategy_version=resolved.version,
            )
        )
        if run.metrics is None:
            code = None if run.error is None else run.error.code
            return {
                "ref": name,
                "symbol": config.symbols[0],
                "status": run.status,
                "error": code,
                "metrics": None,
            }
        metrics = run.metrics
        session = curve.metrics.total_return_pct
        strategy_return = metrics.total_return_pct
        vs = None if session is None or strategy_return is None else session - strategy_return
        return {
            "ref": name,
            "symbol": config.symbols[0],
            "status": run.status,
            "error": None,
            "vs_session_pct": vs,
            "metrics": {
                "total_return_pct": metrics.total_return_pct,
                "buy_and_hold_return_pct": metrics.buy_and_hold_return_pct,
                "max_drawdown_pct": metrics.max_drawdown_pct,
                "sharpe": metrics.sharpe,
                "sortino": metrics.sortino,
                "calmar": metrics.calmar,
                "trades": metrics.trades_all.trades,
                "win_rate_pct": metrics.trades_all.win_rate_pct,
                "profit_factor": metrics.trades_all.profit_factor,
                "fees_paid": metrics.fees_paid,
                "final_equity": metrics.final_equity,
            },
        }

    # Compare

    async def compare(
        self, symbol: str, start: int, end: int, include_backtests: bool
    ) -> dict[str, Any]:
        """Strategy runs, trade sessions and supervisor sessions on one symbol whose periods
        overlap [start, end). Backtests are added only on request, labelled as history."""
        if start >= end:
            raise invalid_request("start", "start must be before end (ms since the epoch, UTC)")
        now = self._clock()
        rows: list[dict[str, Any]] = []
        for record in self._store.recent(COMPARE_LIMIT):
            config = record.config
            row_end = record.state.ended if record.state.ended is not None else now
            if symbol in config.symbols and config.created < end and row_end > start:
                rows.append(await self._agent_row(record, now))
        if self._live is not None:
            for view in await self._live.runs(RUN_LIMIT):
                run = view.record.config
                row_end = view.record.state.ended if view.record.state.ended is not None else now
                if (
                    run.parent_agent_id is None
                    and run.symbol == symbol
                    and run.created < end
                    and row_end > start
                ):
                    rows.append(await self._run_row(view, now))
        if include_backtests:
            found, _ = await self._registry.search(RunQuery(symbol=symbol, limit=HISTORY_LIMIT))
            rows.extend(
                _history_row(r)
                for r in found
                if r.status == "done" and r.start < end and r.end > start
            )
        rows.sort(key=lambda row: (row["period"]["start"], row["id"]))
        return {"symbol": symbol, "start": start, "end": end, "rows": rows}

    async def _agent_row(self, record: AgentRecord, now: int) -> dict[str, Any]:
        config = record.config
        end = record.state.ended if record.state.ended is not None else now
        decisions = self._store.all_decisions(config.agent_id)
        acted = [d for d in decisions if d.action not in NON_DECISIONS]
        flags = [
            bool(d.outcome.hit_4h) for d in acted if d.outcome and d.outcome.hit_4h is not None
        ]
        missing = sum(1 for d in acted if d.outcome and d.outcome.missing)
        curve, notes = await self._agent_curve(record, end, len(flags), missing)
        models = [d.model for d in acted if d.model]
        label = f"{config.driver} {models[-1]}" if models else config.driver
        if config.kind == KIND_SUPERVISE:
            label = ", ".join(f"{a.name}@{a.version}" for a in config.allowed)
        return {
            "kind": config.kind,
            "id": config.agent_id,
            "label": label,
            "period": {"start": config.created, "end": end},
            **_row_numbers(curve),
            "decisions": len(acted),
            "hit_rate_4h_pct": rate_of(flags).pct,
            "warnings": notes,
        }

    async def _run_row(self, view: RunView, now: int) -> dict[str, Any]:
        config = view.record.config
        end = view.record.state.ended if view.record.state.ended is not None else now
        assets = {config.symbol: Assets(config.base_asset, config.quote_asset)}
        curve, notes = await self._curve(
            view.equity,
            view.fills,
            assets,
            config.start_value,
            config.timeframe,
            [config.symbol],
            config.created,
            end,
            None,
            0,
        )
        return {
            "kind": "strategy",
            "id": config.run_id,
            "label": config.label,
            "period": {"start": config.created, "end": end},
            **_row_numbers(curve),
            "decisions": None,
            "hit_rate_4h_pct": None,
            "warnings": notes,
        }

    def _found(self, agent_id: str) -> AgentRecord:
        record = self._store.load(agent_id)
        if record is None:
            raise _not_found(agent_id)
        return record


def _symbol_of(
    record: AgentRecord,
    placed: Sequence[Order],
    cancelled: Sequence[Order],
    children: Sequence[RunView],
) -> str:
    """The symbol a decision is about: its first order's, else its first child's, else the
    session's first symbol."""
    if placed:
        return placed[0].symbol
    if cancelled:
        return cancelled[0].symbol
    if children:
        return children[0].record.config.symbol
    return record.config.symbols[0]


def _forward(curve: _Curve) -> dict[str, Any]:
    metrics = curve.metrics
    return {
        "return_pct": metrics.total_return_pct,
        "max_drawdown_pct": metrics.max_drawdown_pct,
        "sharpe": metrics.sharpe,
        "sortino": metrics.sortino,
        "calmar": metrics.calmar,
        "win_rate_pct": metrics.win_rate_pct,
        "profit_factor": metrics.profit_factor,
        "exposure_pct": metrics.exposure_pct,
    }


def _row_numbers(curve: _Curve) -> dict[str, Any]:
    metrics = curve.metrics
    return {
        "return_pct": metrics.total_return_pct,
        "max_drawdown_pct": metrics.max_drawdown_pct,
        "sharpe": metrics.sharpe,
        "excess_pct": curve.excess_pct,
    }


def _history_row(run: RunRow) -> dict[str, Any]:
    excess = None
    if run.total_return_pct is not None and run.buy_and_hold_return_pct is not None:
        excess = run.total_return_pct - run.buy_and_hold_return_pct
    return {
        "kind": "backtest",
        "id": run.run_id,
        "label": f"history: {run.strategy}@{run.strategy_version}" if run.strategy else "history",
        "history": True,
        "period": {"start": run.start, "end": run.end},
        "return_pct": run.total_return_pct,
        "max_drawdown_pct": run.max_drawdown_pct,
        "sharpe": run.sharpe,
        "excess_pct": excess,
        "decisions": None,
        "hit_rate_4h_pct": None,
        "warnings": [],
    }


def _decision_block(decisions: Sequence[DecisionRecord]) -> dict[str, Any]:
    acted = [d for d in decisions if d.action not in NON_DECISIONS]
    confidences = [float(d.confidence) for d in acted if d.confidence is not None]
    calibrated = [
        d for d in acted if d.confidence is not None and d.outcome and d.outcome.hit_4h is not None
    ]
    calibration: dict[str, Any] = {}
    for bucket in BUCKETS:
        flags = [
            bool(d.outcome.hit_4h)
            for d in calibrated
            if d.outcome and d.confidence is not None and bucket_of(d.confidence) == bucket
        ]
        calibration[bucket] = _rate(rate_of(flags))
    return {
        "count": len(acted),
        "by_action": dict(sorted(Counter(d.action for d in decisions).items())),
        "hit_rate_1h": _rate(
            rate_of(
                [
                    bool(d.outcome.hit_1h)
                    for d in acted
                    if d.outcome and d.outcome.hit_1h is not None
                ]
            )
        ),
        "hit_rate_4h": _rate(
            rate_of(
                [
                    bool(d.outcome.hit_4h)
                    for d in acted
                    if d.outcome and d.outcome.hit_4h is not None
                ]
            )
        ),
        "average_confidence": None if not confidences else sum(confidences) / len(confidences),
        "calibration": calibration,
        "pending": sum(1 for d in acted if d.outcome is None or not d.outcome.final),
        "missing": sum(1 for d in acted if d.outcome and d.outcome.missing),
    }


def _cost_block(decisions: Sequence[DecisionRecord]) -> dict[str, Any]:
    refusals: Counter[str] = Counter()
    for decision in decisions:
        for refusal in decision.refusals:
            refusals[str(refusal.get("limit", "unknown"))] += 1
    return {
        "model_calls": sum(d.model_calls for d in decisions),
        "tokens_in": sum(d.tokens_in or 0 for d in decisions),
        "tokens_out": sum(d.tokens_out or 0 for d in decisions),
        "thinking_ms": sum(d.latency_ms or 0 for d in decisions),
        "refusals_by_limit": dict(sorted(refusals.items())),
    }


__all__ = ["AgentReports", "ReportMarket"]
