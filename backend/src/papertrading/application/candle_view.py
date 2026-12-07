"""F20: stored candles for the web charts. Resamples to a larger timeframe when a range has too many
candles, and keeps the values exact as decimal strings in the response."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.runs import invalid_request
from papertrading.domain.models import Candle

MAX_CANDLES = 20_000


@dataclass(frozen=True)
class ViewCandle:
    time: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


def _dec(value: float) -> Decimal:
    return Decimal(repr(value))


def candle_count(start: int, end: int, timeframe: str) -> int:
    step = TIMEFRAME_MS[timeframe]
    return -(-(end - start) // step)


def serve_timeframe(start: int, end: int, timeframe: str) -> str:
    """The timeframe to serve: the asked one, or the first larger one that keeps the count under
    MAX_CANDLES. Raises invalid_request when even the largest timeframe is too fine."""
    order = list(TIMEFRAME_MS)
    candidates = order[order.index(timeframe) :]
    for candidate in candidates:
        if candle_count(start, end, candidate) <= MAX_CANDLES:
            return candidate
    raise invalid_request(
        "end", f"the range has more than {MAX_CANDLES} candles even at 1d; choose a shorter range"
    )


def resample(candles: Sequence[Candle], timeframe: str, served: str) -> list[ViewCandle]:
    """Aggregate candles to the served timeframe: first open, highest high, lowest low, last close,
    summed volume. Input must be in time order and already cut to what may be shown."""
    if served == timeframe:
        return [
            ViewCandle(c.t, _dec(c.o), _dec(c.h), _dec(c.l), _dec(c.c), _dec(c.v)) for c in candles
        ]
    step = TIMEFRAME_MS[served]
    buckets: dict[int, list[Candle]] = {}
    for candle in candles:
        buckets.setdefault(candle.t - candle.t % step, []).append(candle)
    out: list[ViewCandle] = []
    for bucket in sorted(buckets):
        group = buckets[bucket]
        out.append(
            ViewCandle(
                time=bucket,
                open=_dec(group[0].o),
                high=max(_dec(c.h) for c in group),
                low=min(_dec(c.l) for c in group),
                close=_dec(group[-1].c),
                volume=sum((_dec(c.v) for c in group), Decimal(0)),
            )
        )
    return out
