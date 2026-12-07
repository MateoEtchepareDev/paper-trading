"""The buy-and-hold benchmark drawn under a run's equity: the initial quote held in the asset from
the first candle, valued at each candle's close (exact decimal maths, no floats)."""

from collections.abc import Mapping, Sequence
from decimal import Decimal


def buy_and_hold(
    times: Sequence[int], closes: Mapping[int, float], initial: Decimal
) -> list[tuple[int, Decimal]]:
    """One value per time. A missing close keeps the last known price; no first close, no curve."""
    if not times or times[0] not in closes:
        return []
    first = Decimal(repr(closes[times[0]]))
    held: list[tuple[int, Decimal]] = []
    last = first
    for t in times:
        if t in closes:
            last = Decimal(repr(closes[t]))
        held.append((t, initial * last / first))
    return held
