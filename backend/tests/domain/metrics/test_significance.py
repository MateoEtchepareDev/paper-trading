"""F12 AC1 and AC3: significance statistics against the paper formulas written out by hand."""

import itertools
import math
from statistics import NormalDist, fmean, stdev

import pytest

from papertrading.domain.metrics import significance as sig

# A fixed short series of per-candle returns (T = 10).
RETURNS = [0.02, -0.01, 0.03, 0.01, -0.02, 0.04, 0.00, 0.01, 0.015, -0.005]
ATTEMPT_SHARPES = [0.10, -0.05, 0.22, 0.08, 0.15]
EULER_GAMMA = 0.5772156649015329


def phi(z: float) -> float:
    """Standard normal CDF from the error function."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def by_hand_estimate(series: list[float]) -> tuple[int, float, float, float]:
    """T, SR (mean over sample stdev), skewness g3 and kurtosis g4 (not excess)."""
    t = len(series)
    mean = sum(series) / t
    dev = [x - mean for x in series]
    m2 = sum(d**2 for d in dev) / t
    m3 = sum(d**3 for d in dev) / t
    m4 = sum(d**4 for d in dev) / t
    sample_sd = math.sqrt(sum(d**2 for d in dev) / (t - 1))
    return t, mean / sample_sd, m3 / m2**1.5, m4 / m2**2


def by_hand_psr(sr: float, sr_star: float, t: int, g3: float, g4: float) -> float:
    """PSR(SR*) = Phi((SR - SR*) sqrt(T-1) / sqrt(1 - g3 SR + (g4-1)/4 SR^2))."""
    denominator = 1 - g3 * sr + (g4 - 1) / 4 * sr**2
    return phi((sr - sr_star) * math.sqrt(t - 1) / math.sqrt(denominator))


def by_hand_expected_max(attempts: int, variance: float) -> float:
    """SR0 = sqrt(V) ((1-g) Phi^-1(1 - 1/N) + g Phi^-1(1 - 1/(N e)))."""
    if attempts == 1:
        return 0.0
    inv = NormalDist().inv_cdf
    return math.sqrt(variance) * (
        (1 - EULER_GAMMA) * inv(1 - 1 / attempts) + EULER_GAMMA * inv(1 - 1 / (attempts * math.e))
    )


def test_sharpe_and_moments_match_the_hand_calculation() -> None:
    _t, sr, g3, g4 = by_hand_estimate(RETURNS)
    assert sig.sharpe_per_period(RETURNS) == pytest.approx(sr, abs=1e-12)
    assert sig.skewness(RETURNS) == pytest.approx(g3, abs=1e-12)
    assert sig.kurtosis(RETURNS) == pytest.approx(g4, abs=1e-12)
    assert sig.sharpe_per_period(RETURNS) == pytest.approx(fmean(RETURNS) / stdev(RETURNS))


def test_psr_matches_the_hand_calculation_to_1e_6() -> None:
    t, sr, g3, g4 = by_hand_estimate(RETURNS)
    for sr_star in (0.0, 0.05, -0.2):
        expected = by_hand_psr(sr, sr_star, t, g3, g4)
        actual = sig.probabilistic_sharpe(sr, sr_star, t, g3, g4)
        assert actual == pytest.approx(expected, abs=1e-6)


def test_deflated_sharpe_with_attempt_variance_matches_the_hand_calculation() -> None:
    t, sr, g3, g4 = by_hand_estimate(RETURNS)
    n = len(ATTEMPT_SHARPES)
    variance = sum((s - fmean(ATTEMPT_SHARPES)) ** 2 for s in ATTEMPT_SHARPES) / (n - 1)
    sr0 = by_hand_expected_max(n, variance)
    expected = by_hand_psr(sr, sr0, t, g3, g4)
    actual = sig.deflated_sharpe(RETURNS, ATTEMPT_SHARPES, n)
    assert actual == pytest.approx(expected, abs=1e-6)


def test_deflated_sharpe_with_one_sharpe_uses_the_estimate_variance() -> None:
    t, sr, g3, g4 = by_hand_estimate(RETURNS)
    denominator = 1 - g3 * sr + (g4 - 1) / 4 * sr**2
    variance = denominator / (t - 1)
    expected = by_hand_psr(sr, by_hand_expected_max(4, variance), t, g3, g4)
    actual = sig.deflated_sharpe(RETURNS, [sr], 4)
    assert actual == pytest.approx(expected, abs=1e-6)


def test_one_attempt_gives_the_probabilistic_sharpe_against_zero() -> None:
    t, sr, g3, g4 = by_hand_estimate(RETURNS)
    expected = by_hand_psr(sr, 0.0, t, g3, g4)
    assert sig.deflated_sharpe(RETURNS, ATTEMPT_SHARPES, 1) == pytest.approx(expected, abs=1e-6)
    assert sig.expected_max_sharpe(1, 0.5) == 0.0


def test_deflated_sharpe_goes_down_as_attempts_go_up() -> None:
    values = [sig.deflated_sharpe(RETURNS, ATTEMPT_SHARPES, n) for n in range(1, 60)]
    values = [v for v in values if v is not None]
    assert len(values) == 59
    assert all(later < earlier for earlier, later in itertools.pairwise(values))


def test_t_statistic_matches_statistics_module() -> None:
    pnls = [12.5, -4.0, 7.25, -3.5, 9.0, 1.0]
    expected = fmean(pnls) / (stdev(pnls) / math.sqrt(len(pnls)))
    assert sig.t_statistic(pnls) == pytest.approx(expected, abs=1e-12)


def test_bootstrap_is_repeatable_and_inside_the_trade_bounds() -> None:
    trips = [0.05, -0.02, 0.03, -0.01, 0.04, 0.02, -0.03, 0.01]
    first = sig.bootstrap_return_ci(trips)
    second = sig.bootstrap_return_ci(trips)
    assert first is not None and first == second
    low, high = first
    lowest = ((1 + min(trips)) ** len(trips) - 1) * 100
    highest = ((1 + max(trips)) ** len(trips) - 1) * 100
    assert lowest <= low <= high <= highest


def test_bootstrap_needs_five_trades() -> None:
    assert sig.bootstrap_return_ci([0.1, -0.1, 0.2, 0.05]) is None


def test_constant_series_gives_none_not_nan() -> None:
    flat = [0.01] * 10
    assert sig.sharpe_per_period(flat) is None
    assert sig.skewness(flat) is None
    assert sig.kurtosis(flat) is None
    assert sig.deflated_sharpe(flat, ATTEMPT_SHARPES, 5) is None
    assert sig.t_statistic([3.0, 3.0, 3.0]) is None
    assert sig.t_statistic([3.0]) is None
    assert sig.probabilistic_sharpe(0.1, 0.0, 1, 0.0, 3.0) is None
