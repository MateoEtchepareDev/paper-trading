"""The holdout cutoff: a frozen candle time after which data is hidden from backtests."""

import math


def frozen_cutoff(earliest: int, latest: int, holdout_pct: float, step: int) -> int:
    """Open time of the first hidden candle: latest - pct% of the span, aligned down to a candle.

    `earliest` and `latest` are the open times of the first and last stored candles.
    """
    raw = latest - holdout_pct / 100.0 * (latest - earliest)
    return math.floor(raw / step) * step


def clip_period(start: int, end: int, cutoff: int) -> tuple[int, int] | None:
    """Clip [start, end) to end at the cutoff. None when the whole period is hidden."""
    if start >= cutoff:
        return None
    return start, min(end, cutoff)
