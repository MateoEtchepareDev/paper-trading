"""Live run numbers: return, realised and unrealised P&L, APR, drawdown, fees and, from 30 points,
the Sharpe and Sortino ratios (F07 formulas) on the live equity curve.

Unrealised P&L is the total change in equity minus the realised P&L of the closed positions, so
it also holds fees paid on open positions. APR is shown only after 24 hours of runtime.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from papertrading.domain.metrics.returns import period_returns
from papertrading.domain.metrics.risk import max_drawdown, sharpe, sortino
from papertrading.domain.models import Fill

METRICS_MIN_POINTS = 30
APR_MIN_RUNTIME_MS = 86_400_000
_DAY_MS = 86_400_000
_ZERO = Decimal("0")
_HUNDRED = Decimal("100")
_DAYS_PER_YEAR = 365


@dataclass(frozen=True, slots=True)
class Performance:
    runtime_ms: int
    return_pct: Decimal
    realized: Decimal
    unrealized: Decimal
    apr_pct: Decimal | None
    max_drawdown_pct: float | None
    fees: Mapping[str, Decimal]
    fills: int
    sharpe: float | None
    sortino: float | None


def fees_by_asset(fills: Sequence[Fill]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for fill in fills:
        totals[fill.commission_asset] = totals.get(fill.commission_asset, _ZERO) + fill.commission
    return totals


def performance(
    start: Decimal,
    equity: Sequence[tuple[int, Decimal]],
    realized: Decimal,
    fills: Sequence[Fill],
    runtime_ms: int,
    periods_per_year: float,
) -> Performance:
    final = equity[-1][1] if equity else start
    change = final - start
    return_pct = change / start * _HUNDRED if start > _ZERO else _ZERO
    apr = None
    if runtime_ms >= APR_MIN_RUNTIME_MS:
        apr = return_pct * Decimal(_DAYS_PER_YEAR * _DAY_MS) / Decimal(runtime_ms)
    values = [float(value) for _, value in equity]
    drawdown = max_drawdown([t for t, _ in equity], values)
    ratio_sharpe: float | None = None
    ratio_sortino: float | None = None
    if len(values) >= METRICS_MIN_POINTS:
        returns = period_returns(values)
        ratio_sharpe = sharpe(returns, 0.0, periods_per_year)
        ratio_sortino = sortino(returns, 0.0, periods_per_year)
    return Performance(
        runtime_ms=runtime_ms,
        return_pct=return_pct,
        realized=realized,
        unrealized=change - realized,
        apr_pct=apr,
        max_drawdown_pct=None if drawdown is None else drawdown.max_pct,
        fees=fees_by_asset(fills),
        fills=len(fills),
        sharpe=ratio_sharpe,
        sortino=ratio_sortino,
    )
