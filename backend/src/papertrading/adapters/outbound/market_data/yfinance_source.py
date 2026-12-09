"""Stock, ETF and index candles from Yahoo Finance through yfinance (venue `yahoo`).

yfinance is unofficial and for personal use: the data stays local. The download is a seam (a
function from ticker, interval and UTC ms range to a yfinance-shaped frame), so tests replace it
with recorded frames and never reach the network. yfinance is imported only by the default seam.
Prices are adjusted for splits and dividends. Daily and weekly candles are stamped at the session
open (09:30 America/New_York, in UTC ms); intraday candles use Yahoo's New York timestamps.
"""

import asyncio
import time
import warnings
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.market.calendar import (
    DAILY_FRAMES,
    DAY_MS,
    INTRADAY_MINUTES,
    NEW_YORK,
    SESSION_OPEN,
)
from papertrading.domain.market.stocks import VENUE_YAHOO
from papertrading.domain.models import Candle

VENUE = VENUE_YAHOO
LIMIT_DAYS: dict[str, int] = {"1m": 7, "5m": 60, "15m": 60, "1h": 730}
Downloader = Callable[[str, str, int, int], Any]
Clock = Callable[[], int]


def wall_clock_ms() -> int:
    return int(time.time() * 1000)


def check_limit(timeframe: str, start: int, now: int) -> None:
    """Refuse a start beyond Yahoo's history for the timeframe, before any fetch. The earliest
    allowed start is now minus the limit, rounded up to a bar; the hint names that instant."""
    days = LIMIT_DAYS.get(timeframe)
    if days is None:
        return
    step = INTRADAY_MINUTES[timeframe] * 60_000
    earliest = _round_up(now - days * DAY_MS, step)
    if start >= earliest:
        return
    raise DomainError(
        ErrorInfo(
            code="invalid_request",
            message="Invalid 'start'.",
            hint=(
                f"Yahoo keeps {timeframe} data for the last {days} days only; "
                f"start must be on or after {_utc_stamp(earliest)}"
            ),
            location="start",
        )
    )


def _round_up(value: int, step: int) -> int:
    return -(-value // step) * step


def _utc_stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")


def default_downloader(ticker: str, interval: str, start: int, end: int) -> Any:
    """The real yfinance call, the only place that reaches the network."""
    import yfinance as yf  # lazy: the app starts without yfinance reaching the network

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return yf.download(
            ticker,
            start=_utc_date(start).isoformat(),
            end=(_utc_date(end) + timedelta(days=1)).isoformat(),
            interval=interval,
            auto_adjust=True,
            multi_level_index=False,
            progress=False,
        )


class YahooSource:
    exchange = VENUE

    def __init__(
        self, downloader: Downloader = default_downloader, clock: Clock = wall_clock_ms
    ) -> None:
        self._downloader = downloader
        self._clock = clock

    async def now(self) -> int:
        return self._clock()

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        check_limit(timeframe, start, self._clock())
        frame = await asyncio.to_thread(self._downloader, symbol, timeframe, start, end)
        return candles_from_frame(frame, timeframe, start, end)


def candles_from_frame(frame: Any, timeframe: str, start: int, end: int) -> list[Candle]:
    """Candles in [start, end) from a yfinance frame (Open, High, Low, Close, Volume columns,
    indexed by date for daily frames and by timestamp for intraday ones)."""
    if frame is None or len(frame) == 0:
        return []
    daily = timeframe in DAILY_FRAMES
    candles: dict[int, Candle] = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for stamp, row in frame.iterrows():
            values = [float(row[name]) for name in ("Open", "High", "Low", "Close", "Volume")]
            if any(value != value for value in values):  # NaN: no trade in the bar
                continue
            t = session_open_ms(stamp) if daily else intraday_ms(stamp)
            if start <= t < end:
                o, h, low, c, v = values
                candles[t] = Candle(t=t, o=o, h=h, l=low, c=c, v=v)
    return [candles[t] for t in sorted(candles)]


def session_open_ms(stamp: Any) -> int:
    """A daily stamp at the session open of its New York day, in UTC ms."""
    if getattr(stamp, "tzinfo", None) is not None:
        stamp = stamp.tz_convert(NEW_YORK)
    opening = datetime.combine(stamp.date(), SESSION_OPEN, tzinfo=NEW_YORK)
    return int(opening.timestamp() * 1000)


def intraday_ms(stamp: Any) -> int:
    """An intraday timestamp; a naive one is New York time."""
    if getattr(stamp, "tzinfo", None) is None:
        stamp = stamp.tz_localize(NEW_YORK)
    return int(stamp.timestamp() * 1000)


def _utc_date(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).date()
