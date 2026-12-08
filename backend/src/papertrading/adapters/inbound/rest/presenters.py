"""Maps application records and results to the REST response models."""

from dataclasses import asdict

from papertrading.adapters.inbound.rest.errors import error_body
from papertrading.adapters.inbound.rest.schemas import (
    CompareOut,
    CompareRowOut,
    DifferenceOut,
    MetricsOut,
    NoticeOut,
    RequestOut,
    RunListOut,
    RunOut,
    RunRowOut,
)
from papertrading.application.ports import RunRow
from papertrading.application.runs import Comparison, RunRecord, code_hash
from papertrading.domain.guard.warnings import Notice
from papertrading.domain.metrics.report import Metrics


def metrics_out(m: Metrics | None) -> MetricsOut | None:
    if m is None:
        return None
    return MetricsOut(
        total_return_pct=m.total_return_pct,
        buy_and_hold_return_pct=m.buy_and_hold_return_pct,
        annual_return_pct=m.annual_return_pct,
        max_drawdown_pct=m.max_drawdown_pct,
        sharpe=m.sharpe,
        sortino=m.sortino,
        calmar=m.calmar,
        round_trips=m.trades_all.trades,
        win_rate_pct=m.trades_all.win_rate_pct,
        profit_factor=m.trades_all.profit_factor,
        fees_paid=m.fees_paid,
        net_profit=m.net_profit,
        final_equity=m.final_equity,
        deflated_sharpe=m.deflated_sharpe,
        attempts=m.attempts,
        psr=m.psr,
        t_stat=m.t_stat,
        return_ci_low_pct=m.return_ci_low_pct,
        return_ci_high_pct=m.return_ci_high_pct,
        ambiguous_candles=m.ambiguous_candles,
        magnifier_resolved=m.magnifier_resolved,
        magnifier_missing=m.magnifier_missing,
        magnifier_still_ambiguous=m.magnifier_still_ambiguous,
    )


def notice_out(notices: list[Notice]) -> list[NoticeOut]:
    return [NoticeOut(code=n.code, message=n.message, values=dict(n.values)) for n in notices]


def request_out(record: RunRecord, include_code: bool = False) -> RequestOut:
    req = record.request
    return RequestOut(
        strategy=req.strategy,
        strategy_version=req.strategy_version,
        code_hash=code_hash(req.code),
        symbol=req.symbol,
        timeframe=req.timeframe,
        start=req.start,
        end=req.end,
        params=dict(req.params),
        initial_quote=str(req.initial_quote),
        slippage_bps=str(req.slippage_bps),
        max_volume_pct=None if req.max_volume_pct is None else str(req.max_volume_pct),
        bar_magnifier=req.bar_magnifier,
        seed=req.seed,
        code=req.code if include_code else None,
    )


def run_out(record: RunRecord, include_code: bool = False) -> RunOut:
    return RunOut(
        run_id=record.run_id,
        status=str(record.status),
        kind=record.kind,
        source_run_id=record.source_run_id,
        bars=record.bars,
        quote_asset=record.quote_asset,
        fingerprint=record.fingerprint,
        warnings=list(record.warnings),
        notices=notice_out(record.notices),
        error=None if record.error is None else error_body(record.error),
        metrics=metrics_out(record.metrics),
        request=request_out(record, include_code),
    )


def run_list_out(rows: list[RunRow], total: int, offset: int, limit: int) -> RunListOut:
    return RunListOut(
        total=total,
        offset=offset,
        limit=limit,
        runs=[RunRowOut(**asdict(row)) for row in rows],
    )


def compare_out(comparison: Comparison) -> CompareOut:
    runs = []
    for record in comparison.records:
        m = record.metrics
        runs.append(
            CompareRowOut(
                run_id=record.run_id,
                status=str(record.status),
                strategy=record.request.strategy,
                strategy_version=record.request.strategy_version,
                total_return_pct=None if m is None else m.total_return_pct,
                buy_and_hold_return_pct=None if m is None else m.buy_and_hold_return_pct,
                max_drawdown_pct=None
                if m is None or m.max_drawdown_pct is None
                else -abs(m.max_drawdown_pct),
                sharpe=None if m is None else m.sharpe,
                round_trips=None if m is None else m.trades_all.trades,
                deflated_sharpe=None if m is None else m.deflated_sharpe,
                attempts=None if m is None else m.attempts,
            )
        )
    return CompareOut(
        runs=runs,
        differences=comparison.differences,
        difference_items=[
            DifferenceOut(field=item.field, values=dict(item.values))
            for item in comparison.difference_items
        ],
        best_by_sharpe=comparison.best_by_sharpe,
    )
