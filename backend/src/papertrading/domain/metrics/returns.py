from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise

MS_PER_DAY = 86_400_000


@dataclass(frozen=True)
class MonthReturn:
    year: int
    month: int
    return_pct: float


@dataclass(frozen=True)
class YearReturn:
    year: int
    return_pct: float


def period_returns(values: Sequence[float]) -> list[float]:
    """Simple returns between consecutive values. A step from 0 gives 0 (no meaningful return)."""
    return [cur / prev - 1.0 if prev != 0 else 0.0 for prev, cur in pairwise(values)]


def pct_change(start: float, end: float) -> float | None:
    if start == 0:
        return None
    return (end / start - 1.0) * 100.0


def cagr_pct(
    initial: float, final: float, start_ms: int, end_ms: int, days_per_year: float
) -> float | None:
    days = (end_ms - start_ms) / MS_PER_DAY
    if days <= 0 or initial <= 0 or final <= 0:
        return None
    return ((final / initial) ** (days_per_year / days) - 1.0) * 100.0


def max_run_up_pct(values: Sequence[float]) -> float | None:
    """Largest rise from a running low to a later value, in percent. None if there is none."""
    low: float | None = None
    best = 0.0
    for value in values:
        if low is None or value < low:
            low = value
        if low > 0:
            best = max(best, (value / low - 1.0) * 100.0)
    return best if best > 0 else None


def monthly_returns(times: Sequence[int], returns: Sequence[float]) -> list[MonthReturn]:
    """Compound each period return into the UTC calendar month of the period's end time."""
    growth: dict[tuple[int, int], float] = {}
    for time, ret in zip(times[1:], returns, strict=True):
        when = _utc(time)
        key = (when.year, when.month)
        growth[key] = growth.get(key, 1.0) * (1.0 + ret)
    return [
        MonthReturn(year, month, (value - 1.0) * 100.0)
        for (year, month), value in sorted(growth.items())
    ]


def yearly_returns(times: Sequence[int], returns: Sequence[float]) -> list[YearReturn]:
    """Compound each period return into the UTC calendar year of the period's end time."""
    growth: dict[int, float] = {}
    for time, ret in zip(times[1:], returns, strict=True):
        year = _utc(time).year
        growth[year] = growth.get(year, 1.0) * (1.0 + ret)
    return [YearReturn(year, (value - 1.0) * 100.0) for year, value in sorted(growth.items())]


def _utc(time_ms: int) -> datetime:
    return datetime.fromtimestamp(time_ms / 1000, tz=UTC)
