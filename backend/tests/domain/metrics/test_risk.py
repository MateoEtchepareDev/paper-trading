import math

import numpy as np
import pytest

from papertrading.domain.metrics import risk
from papertrading.domain.metrics.returns import MS_PER_DAY

from . import HOUR_MS

RETURNS = [0.012, -0.005, 0.021, -0.017, 0.008, 0.003, -0.011, 0.019, -0.002, 0.007]
BENCH = [0.01, -0.004, 0.015, -0.02, 0.006, 0.002, -0.009, 0.012, 0.001, 0.005]
PPY = 252.0
RF_ANNUAL = 0.05


def _rf_period() -> float:
    return (1.0 + RF_ANNUAL) ** (1.0 / PPY) - 1.0


def test_ac2_sharpe_by_hand() -> None:
    # mean 0.2, population standard deviation 0.1, periods_per_year 4: 0.2 / 0.1 * 2
    assert risk.sharpe([0.1, 0.3], 0.0, 4.0) == pytest.approx(4.0, abs=1e-9)


def test_ac2_sharpe_matches_numpy() -> None:
    arr = np.array(RETURNS)
    rf = _rf_period()
    expected = (arr.mean() - rf) / arr.std(ddof=0) * math.sqrt(PPY)

    assert risk.sharpe(RETURNS, rf, PPY) == pytest.approx(float(expected), rel=1e-9)


def test_ac2_sortino_by_hand() -> None:
    # mean 0.1; downside squares 0, 0.01, 0 -> mean 0.01 / 3; sortino = 0.1 / sqrt(0.01 / 3)
    assert risk.sortino([0.1, -0.1, 0.3], 0.0, 1.0) == pytest.approx(math.sqrt(3.0), rel=1e-12)


def test_ac2_sortino_matches_numpy() -> None:
    arr = np.array(RETURNS)
    rf = _rf_period()
    downside = np.sqrt(np.mean(np.minimum(arr - rf, 0.0) ** 2))
    expected = (arr.mean() - rf) / downside * math.sqrt(PPY)

    assert risk.sortino(RETURNS, rf, PPY) == pytest.approx(float(expected), rel=1e-9)


def test_ac2_annual_volatility_by_hand() -> None:
    # population standard deviation 0.1, periods_per_year 4: 0.1 * 2 * 100
    assert risk.annual_volatility_pct([0.1, 0.3], 4.0) == pytest.approx(20.0, abs=1e-9)


def test_ac2_annual_volatility_matches_numpy() -> None:
    expected = float(np.array(RETURNS).std(ddof=0) * math.sqrt(PPY) * 100.0)

    assert risk.annual_volatility_pct(RETURNS, PPY) == pytest.approx(expected, rel=1e-9)


def test_ac2_max_drawdown_by_hand() -> None:
    times = [i * HOUR_MS for i in range(6)]
    values = [100.0, 120.0, 90.0, 100.0, 130.0, 60.0]

    drawdown = risk.max_drawdown(times, values)

    assert drawdown is not None
    # worst fall: 60 / 130 - 1
    assert drawdown.max_pct == pytest.approx((60.0 / 130.0 - 1.0) * 100.0, abs=1e-9)
    assert drawdown.bars == 2
    # longest stretch below the peak 120: candles at 2 h and 3 h, from the peak at 1 h to 3 h
    assert drawdown.days == pytest.approx(2 * HOUR_MS / MS_PER_DAY, abs=1e-12)


def test_ac3_max_drawdown_none_without_drawdown() -> None:
    times = [i * HOUR_MS for i in range(4)]

    assert risk.max_drawdown(times, [100.0, 101.0, 105.0, 110.0]) is None
    assert risk.max_drawdown([], []) is None


def test_ac2_calmar_by_hand() -> None:
    assert risk.calmar(50.0, -25.0) == pytest.approx(2.0, abs=1e-9)


def test_ac3_calmar_none_without_drawdown_or_return() -> None:
    assert risk.calmar(50.0, None) is None
    assert risk.calmar(None, -25.0) is None
    assert risk.calmar(50.0, 0.0) is None


def test_ac2_beta_alpha_correlation_by_hand() -> None:
    bench = [0.1, 0.2, -0.1]
    returns = [2.0 * b for b in bench]

    result = risk.benchmark(returns, bench, 12.0)

    assert result.beta == pytest.approx(2.0, abs=1e-12)
    assert result.alpha_annual_pct == pytest.approx(0.0, abs=1e-9)
    assert result.correlation == pytest.approx(1.0, abs=1e-12)


def test_ac2_beta_alpha_correlation_match_numpy() -> None:
    arr = np.array(RETURNS)
    bench = np.array(BENCH)
    beta = float(np.cov(arr, bench, ddof=0)[0, 1] / np.var(bench))
    alpha = float((arr.mean() - beta * bench.mean()) * PPY * 100.0)
    corr = float(np.corrcoef(arr, bench)[0, 1])

    result = risk.benchmark(RETURNS, BENCH, PPY)

    assert result.beta == pytest.approx(beta, rel=1e-9)
    assert result.alpha_annual_pct == pytest.approx(alpha, rel=1e-9)
    assert result.correlation == pytest.approx(corr, rel=1e-9)


def test_ac3_flat_series_gives_none_for_volatility_and_ratios() -> None:
    flat = [0.0, 0.0, 0.0]

    assert risk.annual_volatility_pct(flat, PPY) is None
    assert risk.sharpe(flat, 0.0, PPY) is None
    assert risk.sortino(flat, 0.0, PPY) is None


def test_ac3_single_return_gives_none() -> None:
    assert risk.annual_volatility_pct([0.1], PPY) is None
    assert risk.sharpe([0.1], 0.0, PPY) is None
    assert risk.benchmark([0.1], [0.1], PPY) == risk.Benchmark(None, None, None)
