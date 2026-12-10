"""F23 bar magnifier: which of two exits of one candle fills first, judged by the smaller candles.

Pure functions. The matcher calls `resolve_pair` for an ambiguous pair (a limit leg and a stop leg
of one OCO) and applies the answer; the candles themselves are loaded by the application.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from papertrading.domain.models import Candle, Order, Side

SMALLER_TIMEFRAME: Mapping[str, str] = {
    "5m": "1m",
    "15m": "1m",
    "1h": "1m",
    "4h": "5m",
    "1d": "15m",
}

StopPrice = Callable[[Candle], Decimal | None]


@dataclass(frozen=True, slots=True)
class Resolution:
    winner: Literal["limit", "stop"] | None
    reason: Literal["resolved", "still_ambiguous", "no_trigger"]
    stop_price: Decimal | None = None


def smaller_timeframe(timeframe: str) -> str | None:
    return SMALLER_TIMEFRAME.get(timeframe)


def contiguous_blocks(times: Sequence[int], step: int) -> list[tuple[int, int]]:
    """The [start, end) ranges covering the sorted candle open times, one per unbroken run."""
    blocks: list[tuple[int, int]] = []
    for t in sorted(set(times)):
        if blocks and blocks[-1][1] == t:
            blocks[-1] = (blocks[-1][0], t + step)
        else:
            blocks.append((t, t + step))
    return blocks


def complete_blocks(
    candles: Sequence[Candle], times: Sequence[int], step: int, small_step: int
) -> dict[int, tuple[Candle, ...]]:
    """The smaller candles of each run candle, in time order. A candle with any of its smaller
    candles missing is left out, so the matcher counts it as missing."""
    by_time = {candle.t: candle for candle in candles}
    found: dict[int, tuple[Candle, ...]] = {}
    expected = step // small_step
    for t in times:
        smalls = tuple(by_time[s] for s in range(t, t + step, small_step) if s in by_time)
        if len(smalls) == expected:
            found[t] = smalls
    return found


def limit_fires(order: Order, candle: Candle) -> bool:
    """The same strict-through rule as a resting limit (F06)."""
    price = order.price
    if price is None:
        return False
    if order.side is Side.BUY:
        return Decimal(str(candle.l)) < price
    return Decimal(str(candle.h)) > price


def resolve_pair(
    limit: Order,
    smalls: Sequence[Candle],
    stop_price: StopPrice,
    limit_trigger: StopPrice | None = None,
) -> Resolution:
    """Walk the smaller candles in time order. The first one where either leg triggers decides.
    Both in the same smaller candle is still ambiguous: the caller keeps the worse outcome.
    A leg that is a stop (an attached take profit, F26) fires on `limit_trigger`, its trigger walk;
    a resting limit fires on its price."""
    for candle in smalls:
        fires = (
            limit_fires(limit, candle)
            if limit_trigger is None
            else (limit_trigger(candle) is not None)
        )
        stop = stop_price(candle)
        if stop is not None:
            if fires:
                return Resolution(None, "still_ambiguous")
            return Resolution("stop", "resolved", stop)
        if fires:
            return Resolution("limit", "resolved")
    return Resolution(None, "no_trigger")
