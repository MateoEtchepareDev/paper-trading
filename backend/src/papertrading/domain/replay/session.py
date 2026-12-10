"""F27 bar replay: the cursor over the stored bars of a session. Pure: no I/O, no clock.

The cursor reveals bars in time order and only forward. Everything a session shows uses the
revealed bars, so no bar after the cursor can reach a chart, an indicator or a matcher."""

import re
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, replace

from papertrading.domain.agent.indicators import ema, rsi
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.models import Candle

MAX_STEP = 500
MAX_BARS = 200
MAX_OPEN_SESSIONS = 5
MAX_PERIOD = 500
_INDICATOR = re.compile(r"^(sma|ema|rsi)(\d{1,3})$")


@dataclass(frozen=True)
class ReplayCursor:
    bars: tuple[Candle, ...]  # the stored range, in time order
    revealed: int  # bars revealed so far; the cursor is the last of them

    def __post_init__(self) -> None:
        if not 0 <= self.revealed <= len(self.bars):
            raise ValueError("revealed must be from 0 to the number of bars")

    @property
    def last(self) -> Candle | None:
        return self.bars[self.revealed - 1] if self.revealed else None


def reveal(cursor: ReplayCursor, count: int) -> ReplayCursor:
    """Reveal up to `count` more bars. At the end of the stored range it reveals no more."""
    if count < 0:
        raise ValueError("count must be 0 or more")
    return replace(cursor, revealed=min(cursor.revealed + count, len(cursor.bars)))


def count_until(bars: Sequence[Candle], time_ms: int) -> int:
    """How many bars open at or before `time_ms`."""
    return bisect_right([bar.t for bar in bars], time_ms)


def jump_to(cursor: ReplayCursor, time_ms: int) -> ReplayCursor:
    """Move the cursor to the last bar at or before `time_ms`. Going back is refused."""
    target = count_until(cursor.bars, time_ms)
    if target < cursor.revealed:
        raise DomainError(
            ErrorInfo(
                code="replay.rewind",
                message="A replay only moves forward.",
                hint="start a new replay to see an earlier part again",
                location="time",
            )
        )
    return reveal(cursor, target - cursor.revealed)


def visible(cursor: ReplayCursor, limit: int, until: int | None = None) -> tuple[Candle, ...]:
    """The last `limit` revealed bars, or the last ones at or before `until` when it is given."""
    end = cursor.revealed
    if until is not None:
        end = min(end, count_until(cursor.bars, until))
    return tuple(cursor.bars[max(0, end - limit) : end])


def parse_indicator(name: str) -> tuple[str, int]:
    """`sma20`, `ema9` or `rsi14` as (kind, period). Anything else is refused."""
    found = _INDICATOR.match(name)
    if found is None or not 2 <= int(found.group(2)) <= MAX_PERIOD:
        raise DomainError(
            ErrorInfo(
                code="invalid_request",
                message=f"Unknown indicator {name!r}.",
                hint="use sma, ema or rsi with a period from 2 to 500, such as sma20",
                location="indicators",
            )
        )
    return found.group(1), int(found.group(2))


def indicator_values(bars: Sequence[Candle], names: Sequence[str]) -> dict[str, float | None]:
    """Each indicator at the last of `bars` (None while there are too few bars)."""
    closes = [bar.c for bar in bars]
    values: dict[str, float | None] = {}
    for name in names:
        kind, period = parse_indicator(name)
        if kind == "sma":
            values[name] = sum(closes[-period:]) / period if len(closes) >= period else None
        elif kind == "ema":
            values[name] = ema(closes, period)
        else:
            values[name] = rsi(closes, period)
    return values


def _error(code: str, message: str, hint: str) -> DomainError:
    return DomainError(ErrorInfo(code=code, message=message, hint=hint))


def closed_error() -> DomainError:
    return _error(
        "replay.closed",
        "This replay is stopped.",
        "its run is saved; start a new replay to trade again",
    )


def limit_error() -> DomainError:
    return _error(
        "replay.limit",
        f"{MAX_OPEN_SESSIONS} replays are already open.",
        "stop one of them first with replay_stop",
    )


def too_many_bars_error(what: str, limit: int) -> DomainError:
    return _error(
        "replay.too_many_bars",
        f"At most {limit} {what} per call.",
        f"ask for {limit} or fewer",
    )


def no_data_error(symbol: str, timeframe: str) -> DomainError:
    return _error(
        "replay.no_data",
        f"No candles are stored for {symbol} {timeframe} at this time.",
        "download the candles on the Data page first, or check the dates",
    )


def not_found_error(replay_id: str) -> DomainError:
    return _error(
        "replay.not_found",
        f"No replay {replay_id}.",
        "replay ids look like p-1a2b3c4d; start one with replay_start",
    )
