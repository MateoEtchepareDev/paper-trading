"""Sessions of US equities and the annualisation of each asset class.

Stock candles exist only in the regular session (09:30 to 16:00 America/New_York, or
to 13:00 on the NYSE half days). Nights,
weekends and holidays have no candles, so they are not gaps; a day with some candles is a trading
day, and a missing session candle on a trading day is a gap. Daily and weekly candles are stamped
at the session open. No calendar library: the session is fixed.
"""

from collections.abc import Iterator, Sequence
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

CRYPTO = "crypto"
STOCK = "stock"
ETF = "etf"
INDEX = "index"
ASSET_CLASSES = (CRYPTO, STOCK, ETF, INDEX)
EQUITY_CLASSES = frozenset({STOCK, ETF, INDEX})
NEW_YORK = ZoneInfo("America/New_York")
SESSION_OPEN = time(9, 30)
SESSION_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
DAY_MS = 86_400_000
TRADING_DAYS_PER_YEAR = 252
CRYPTO_DAYS_PER_YEAR = 365
DAILY_FRAMES = frozenset({"1d"})
INTRADAY_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}


def is_early_close(day: date) -> bool:
    """The NYSE half days: the day after Thanksgiving, Christmas Eve on a weekday, and July 3 when
    it is a weekday and July 4 is not a Saturday (then the holiday is observed on July 3)."""
    if day.weekday() >= 5:
        return False
    if day == _thanksgiving(day.year) + timedelta(days=1):
        return True
    if (day.month, day.day) == (12, 24):
        return True
    return (day.month, day.day) == (7, 3) and date(day.year, 7, 4).weekday() != 5


def session_close(day: date) -> time:
    return EARLY_CLOSE if is_early_close(day) else SESSION_CLOSE


def _thanksgiving(year: int) -> date:
    """The fourth Thursday of November."""
    first = date(year, 11, 1)
    return first + timedelta(days=(3 - first.weekday()) % 7 + 21)


def is_equity(asset_class: str) -> bool:
    return asset_class in EQUITY_CLASSES


def days_per_year(asset_class: str) -> int:
    return CRYPTO_DAYS_PER_YEAR if asset_class == CRYPTO else TRADING_DAYS_PER_YEAR


def periods_per_year(asset_class: str, timeframe: str, step_ms: int) -> float:
    """Bars per year for annualising returns: 365 days of 24 hours for crypto, and 252 trading
    days times the session's bars for equities (7 hourly bars, 390 one-minute bars, and so on)."""
    if asset_class == CRYPTO:
        return CRYPTO_DAYS_PER_YEAR * DAY_MS / step_ms
    if timeframe == "1d":
        return float(TRADING_DAYS_PER_YEAR)
    return float(TRADING_DAYS_PER_YEAR * len(session_opens(date(2026, 1, 5), timeframe)))


def session_opens(day: date, timeframe: str) -> list[int]:
    """UTC ms of the session's candles on one trading day, in order."""
    return list(_session_cache(day, timeframe))


@lru_cache(maxsize=4096)
def _session_cache(day: date, timeframe: str) -> tuple[int, ...]:
    if day.weekday() >= 5:
        return ()
    opening = datetime.combine(day, SESSION_OPEN, tzinfo=NEW_YORK)
    if timeframe in DAILY_FRAMES:
        return (_ms(opening),)
    minutes = INTRADAY_MINUTES[timeframe]
    closing = datetime.combine(day, session_close(day), tzinfo=NEW_YORK)
    bars: list[int] = []
    current = opening
    while current < closing:
        bars.append(_ms(current))
        current += timedelta(minutes=minutes)
    return tuple(bars)


def day_of(t: int) -> date:
    """The New York calendar day of a UTC ms time."""
    return datetime.fromtimestamp(t / 1000, tz=NEW_YORK).date()


def is_session_time(t: int, timeframe: str) -> bool:
    return t in _session_cache(day_of(t), timeframe)


def session_times_in(start: int, end: int, timeframe: str) -> Iterator[int]:
    """The session candle times in [start, end), in order."""
    day = day_of(start) - timedelta(days=1)
    last = day_of(end - 1) + timedelta(days=1)
    while day <= last:
        for t in _session_cache(day, timeframe):
            if start <= t < end:
                yield t
        day += timedelta(days=1)


def has_session_time(start: int, end: int, timeframe: str) -> bool:
    return next(session_times_in(start, end, timeframe), None) is not None


def session_gaps(
    times: Sequence[int], timeframe: str, start: int, end: int, step_ms: int
) -> list[tuple[int, int]]:
    """Missing session candles inside [start, end), as half-open ranges. Only days with at least
    one candle are trading days, so nights, weekends and holidays are never gaps."""
    present = {t for t in times if start <= t < end}
    trading_days = sorted({day_of(t) for t in present})
    gaps: list[tuple[int, int]] = []
    for day in trading_days:
        run_start: int | None = None
        last_missing = 0
        for t in _session_cache(day, timeframe):
            if not start <= t < end:
                continue
            if t in present:
                if run_start is not None:
                    gaps.append((run_start, last_missing + step_ms))
                    run_start = None
            else:
                run_start = t if run_start is None else run_start
                last_missing = t
        if run_start is not None:
            gaps.append((run_start, last_missing + step_ms))
    return gaps


def bar_time_ok(t: int, timeframe: str, asset_class: str) -> bool:
    """Whether a candle time is a bar of its market: any step for crypto, a session time for
    equities."""
    if is_equity(asset_class):
        return is_session_time(t, timeframe)
    return True


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)
