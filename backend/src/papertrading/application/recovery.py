"""Recovery planning for a live run (U13): which closed candles a run processes with its orders,
and which it replays without them after a gap.

A run that is up to DIRECT_MAX candles behind processes each one normally. A bigger gap (a
restart, a sleep, or a time jump) replays every missed candle with the strategy's intents
dropped, and the gap is recorded. No trade is invented for the gap.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from papertrading.domain.models import Candle

DIRECT_MAX = 2


@dataclass(frozen=True, slots=True)
class GapRecord:
    from_candle: int
    to_candle: int
    candles: int


@dataclass(frozen=True, slots=True)
class CandlePlan:
    candles: list[Candle]
    replay: bool
    gap: GapRecord | None


def plan_candles(last_candle: int | None, closed: Sequence[Candle]) -> CandlePlan | None:
    """The candles after `last_candle`, oldest first and without duplicates.

    None when there are none.
    """
    by_time: dict[int, Candle] = {}
    for candle in closed:
        if last_candle is None or candle.t > last_candle:
            by_time.setdefault(candle.t, candle)
    pending = [by_time[t] for t in sorted(by_time)]
    if not pending:
        return None
    if last_candle is None or len(pending) <= DIRECT_MAX:
        return CandlePlan(pending, False, None)
    gap = GapRecord(last_candle, pending[-1].t, len(pending))
    return CandlePlan(pending, True, gap)
