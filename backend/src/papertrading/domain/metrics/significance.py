"""Significance statistics (R11): Sharpe, PSR and DSR, t-statistic and a bootstrap interval.

Only the standard library is used. Every function returns None when its value cannot be
computed (too few observations, zero spread), never NaN.
"""

import math
import random
from collections.abc import Sequence
from statistics import NormalDist, fmean, stdev, variance

EULER_GAMMA = 0.5772156649015329
BOOTSTRAP_RESAMPLES = 1000
BOOTSTRAP_SEED = 0
BOOTSTRAP_MIN_TRADES = 5
_STD = NormalDist()


def sharpe_per_period(returns: Sequence[float]) -> float | None:
    """Mean over sample standard deviation of the per-candle returns. Not annualised."""
    if len(returns) < 2:
        return None
    spread = stdev(returns)
    if spread == 0:
        return None
    return fmean(returns) / spread


def skewness(returns: Sequence[float]) -> float | None:
    """Third standardised central moment (population form)."""
    moments = _central_moments(returns)
    if moments is None:
        return None
    m2, m3, _ = moments
    return m3 / m2**1.5


def kurtosis(returns: Sequence[float]) -> float | None:
    """Fourth standardised central moment, not excess (a normal series gives 3)."""
    moments = _central_moments(returns)
    if moments is None:
        return None
    m2, _, m4 = moments
    return m4 / m2**2


def _central_moments(values: Sequence[float]) -> tuple[float, float, float] | None:
    if len(values) < 2:
        return None
    centre = fmean(values)
    m2 = fmean([(v - centre) ** 2 for v in values])
    if m2 == 0:
        return None
    m3 = fmean([(v - centre) ** 3 for v in values])
    m4 = fmean([(v - centre) ** 4 for v in values])
    return m2, m3, m4


def _estimate_denominator(sr: float, g3: float, g4: float) -> float:
    return 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr * sr


def probabilistic_sharpe(
    sr: float, sr_star: float, observations: int, g3: float, g4: float
) -> float | None:
    """PSR(SR*): probability that the true per-period Sharpe is above SR* (Bailey and
    Lopez de Prado, 2012). Returns a fraction from 0 to 1."""
    if observations < 2:
        return None
    denominator = _estimate_denominator(sr, g3, g4)
    if denominator <= 0:
        return None
    z = (sr - sr_star) * math.sqrt(observations - 1) / math.sqrt(denominator)
    return _STD.cdf(z)


def expected_max_sharpe(attempts: int, variance_of_sharpe: float) -> float:
    """SR0: the Sharpe expected from the best of `attempts` trials with no skill."""
    if attempts <= 1:
        return 0.0
    scale = math.sqrt(variance_of_sharpe)
    best = _STD.inv_cdf(1.0 - 1.0 / attempts)
    tail = _STD.inv_cdf(1.0 - 1.0 / (attempts * math.e))
    return scale * ((1.0 - EULER_GAMMA) * best + EULER_GAMMA * tail)


def deflated_sharpe(
    returns: Sequence[float], attempt_sharpes: Sequence[float], attempts: int
) -> float | None:
    """DSR: PSR against the Sharpe expected from the best of `attempts` trials.

    `attempt_sharpes` are the per-period Sharpes of those attempts. When there are fewer than
    two, the variance of the estimate itself is used instead.
    """
    sr = sharpe_per_period(returns)
    g3 = skewness(returns)
    g4 = kurtosis(returns)
    if sr is None or g3 is None or g4 is None or len(returns) < 2:
        return None
    if len(attempt_sharpes) >= 2:
        spread = variance(attempt_sharpes)
    else:
        denominator = _estimate_denominator(sr, g3, g4)
        if denominator <= 0:
            return None
        spread = denominator / (len(returns) - 1)
    sr0 = expected_max_sharpe(attempts, spread)
    return probabilistic_sharpe(sr, sr0, len(returns), g3, g4)


def t_statistic(pnls: Sequence[float]) -> float | None:
    """t of the mean P&L of the round trips: mean / (sd / sqrt(n)), needs n >= 2."""
    count = len(pnls)
    if count < 2:
        return None
    spread = stdev(pnls)
    if spread == 0:
        return None
    return fmean(pnls) / (spread / math.sqrt(count))


def bootstrap_return_ci(
    trip_returns: Sequence[float],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float] | None:
    """95% interval (percent) of the compounded total return, from resampling the round trips.

    `trip_returns` are fractions (0.02 for +2%). Needs at least BOOTSTRAP_MIN_TRADES.
    """
    count = len(trip_returns)
    if count < BOOTSTRAP_MIN_TRADES:
        return None
    rng = random.Random(seed)
    totals: list[float] = []
    for _ in range(resamples):
        growth = 1.0
        for _ in range(count):
            growth *= 1.0 + trip_returns[rng.randrange(count)]
        totals.append((growth - 1.0) * 100.0)
    totals.sort()
    return _percentile(totals, 2.5), _percentile(totals, 97.5)


def _percentile(sorted_values: Sequence[float], percent: float) -> float:
    """Linear interpolation between the closest ranks (the numpy default)."""
    position = percent / 100.0 * (len(sorted_values) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    fraction = position - low
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * fraction


def sign_test_p_value(hits: int, trials: int) -> float | None:
    """Two-sided exact binomial (sign) test of `hits` out of `trials` against a 50% chance.

    Returns a p-value from 0 to 1, or None without trials.
    """
    if trials <= 0:
        return None
    low = min(hits, trials - hits)
    tail = sum(math.comb(trials, k) for k in range(low + 1))
    return min(1.0, 2.0 * tail / 2.0**trials)
