"""Technical indicators on closed candles, in pure Python floats, for display only.

Conventions (tests check each one against a NumPy or pandas reference):
- EMA starts from the first value, like pandas `ewm(span=n, adjust=False)`; it is None until
  `period` values exist.
- RSI and ATR use Wilder smoothing, seeded with the simple mean of the first `period` values.
- Bollinger width uses the population standard deviation (ddof=0).
"""

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass

from papertrading.domain.models import Candle

MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9


def ema_series(values: Sequence[float], period: int) -> list[float]:
    """EMA of every value, seeded with the first one (pandas `adjust=False`)."""
    if not values:
        return []
    alpha = 2.0 / (period + 1)
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1 - alpha) * out[-1])
    return out


def ema(values: Sequence[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return ema_series(values, period)[-1]


def _wilder(values: Sequence[float], period: int) -> list[float]:
    """Wilder-smoothed values from index period-1 on; the first is the mean of the first period."""
    smoothed = [sum(values[:period]) / period]
    for value in values[period:]:
        smoothed.append((smoothed[-1] * (period - 1) + value) / period)
    return smoothed


def rsi(closes: Sequence[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    changes = [b - a for a, b in itertools.pairwise(closes)]
    gains = _wilder([max(c, 0.0) for c in changes], period)[-1]
    losses = _wilder([max(-c, 0.0) for c in changes], period)[-1]
    if losses == 0.0:
        return 100.0 if gains > 0.0 else 50.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


@dataclass(frozen=True, slots=True)
class Macd:
    line: float
    signal: float
    histogram: float


def macd(closes: Sequence[float]) -> Macd | None:
    """MACD 12/26/9 on the last value. None until the signal line has `MACD_SIGNAL` values."""
    if len(closes) < MACD_SLOW + MACD_SIGNAL - 1:
        return None
    fast = ema_series(closes, MACD_FAST)
    slow = ema_series(closes, MACD_SLOW)
    line = [f - s for f, s in zip(fast, slow, strict=True)][MACD_SLOW - 1 :]
    signal = ema_series(line, MACD_SIGNAL)[-1]
    return Macd(line[-1], signal, line[-1] - signal)


def macd_histogram_before_last(closes: Sequence[float]) -> float | None:
    previous = macd(closes[:-1])
    return None if previous is None else previous.histogram


def atr(candles: Sequence[Candle], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    ranges: list[float] = []
    for prev, cur in itertools.pairwise(candles):
        ranges.append(
            max(cur.h - cur.l, abs(cur.h - prev.c), abs(cur.l - prev.c)),
        )
    return _wilder(ranges, period)[-1]


def bollinger_width_pct(closes: Sequence[float], period: int = 20, k: float = 2.0) -> float | None:
    if len(closes) < period:
        return None
    window = closes[-period:]
    mean = sum(window) / period
    deviation = math.sqrt(sum((x - mean) ** 2 for x in window) / period)
    if mean == 0.0:
        return None
    return 2 * k * deviation / mean * 100.0


def volume_ratio(volumes: Sequence[float], period: int = 20) -> float | None:
    """The last volume over the mean of the last `period` volumes (that include it)."""
    if len(volumes) < period:
        return None
    average = sum(volumes[-period:]) / period
    if average == 0.0:
        return None
    return volumes[-1] / average


def trend(ema20: float | None, ema50: float | None, close: float) -> str | None:
    if ema20 is None or ema50 is None:
        return None
    if ema20 > ema50 and close > ema20:
        return "up"
    if ema20 < ema50 and close < ema20:
        return "down"
    return "flat"


@dataclass(frozen=True, slots=True)
class Levels:
    prior_day_high: float
    prior_day_low: float
    week_high: float
    week_low: float


def levels(daily: Sequence[Candle]) -> Levels | None:
    """Prior day (the last closed daily candle) and the 7-day high and low."""
    if not daily:
        return None
    week = daily[-7:]
    last = daily[-1]
    return Levels(
        prior_day_high=last.h,
        prior_day_low=last.l,
        week_high=max(c.h for c in week),
        week_low=min(c.l for c in week),
    )
