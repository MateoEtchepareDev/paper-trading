import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import covariance, fmean, pstdev, variance

from papertrading.domain.metrics.returns import MS_PER_DAY


@dataclass(frozen=True)
class Drawdown:
    max_pct: float
    bars: int
    days: float


@dataclass(frozen=True)
class Benchmark:
    alpha_annual_pct: float | None
    beta: float | None
    correlation: float | None


def per_period_risk_free(risk_free_annual: float, periods_per_year: float) -> float:
    return (1.0 + risk_free_annual) ** (1.0 / periods_per_year) - 1.0


def annual_volatility_pct(returns: Sequence[float], periods_per_year: float) -> float | None:
    if len(returns) < 2:
        return None
    spread = pstdev(returns)
    if spread == 0:
        return None
    return spread * math.sqrt(periods_per_year) * 100.0


def sharpe(returns: Sequence[float], risk_free: float, periods_per_year: float) -> float | None:
    if len(returns) < 2:
        return None
    spread = pstdev(returns)
    if spread == 0:
        return None
    return (fmean(returns) - risk_free) / spread * math.sqrt(periods_per_year)


def sortino(returns: Sequence[float], risk_free: float, periods_per_year: float) -> float | None:
    if not returns:
        return None
    downside = math.sqrt(fmean([min(ret - risk_free, 0.0) ** 2 for ret in returns]))
    if downside == 0:
        return None
    return (fmean(returns) - risk_free) / downside * math.sqrt(periods_per_year)


def max_drawdown(times: Sequence[int], values: Sequence[float]) -> Drawdown | None:
    """Worst fall from a running peak, plus the longest stretch spent below a peak.

    Duration is counted from the peak to the last candle of the stretch. None when the
    equity never falls below its running peak.
    """
    if not values:
        return None
    peak = values[0]
    peak_index = 0
    worst = 0.0
    longest_bars = 0
    longest_days = 0.0
    for index, value in enumerate(values):
        if value >= peak:
            peak = value
            peak_index = index
            continue
        if peak > 0:
            worst = min(worst, value / peak - 1.0)
        bars = index - peak_index
        if bars > longest_bars:
            longest_bars = bars
            longest_days = (times[index] - times[peak_index]) / MS_PER_DAY
    if worst == 0:
        return None
    return Drawdown(max_pct=worst * 100.0, bars=longest_bars, days=longest_days)


def calmar(annual_return_pct: float | None, max_drawdown_pct: float | None) -> float | None:
    if annual_return_pct is None or not max_drawdown_pct:
        return None
    return annual_return_pct / abs(max_drawdown_pct)


def benchmark(
    returns: Sequence[float], benchmark_returns: Sequence[float], periods_per_year: float
) -> Benchmark:
    """Beta, alpha and correlation of period returns against the benchmark's period returns."""
    if len(returns) < 2 or len(returns) != len(benchmark_returns):
        return Benchmark(None, None, None)
    var_bench = variance(benchmark_returns)
    if var_bench == 0:
        return Benchmark(None, None, None)
    cov = covariance(returns, benchmark_returns)
    beta = cov / var_bench
    alpha = (fmean(returns) - beta * fmean(benchmark_returns)) * periods_per_year * 100.0
    var_ret = variance(returns)
    correlation = cov / math.sqrt(var_ret * var_bench) if var_ret > 0 else None
    return Benchmark(alpha, beta, correlation)
