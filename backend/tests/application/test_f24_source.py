"""F24 AC1 and AC2: Yahoo candles from the fake downloader, UTC session times, adjusted prices,
session-aware gaps, and the timeframe limits refused before any fetch."""

import pytest

from application.f24_support import (
    DAY_MS,
    NOW,
    RecordingDownloader,
    build_market,
    ms,
    standard_frames,
)
from papertrading.domain.errors import DomainError

SPY_DAYS = (ms(2026, 11, 2), ms(2026, 11, 3), ms(2026, 11, 4), ms(2026, 11, 5), ms(2026, 11, 6))
NOV_9 = ms(2026, 11, 9)


def session(day: int, hour: int = 9, minute: int = 30) -> int:
    """A New York session time on 2026-11-DAY, as UTC ms (EST: 09:30 NY is 14:30 UTC)."""
    return ms(2026, 11, day, hour, minute, zone="NY")


async def test_ac1_daily_candles_are_stored_at_the_session_open_in_utc() -> None:
    # 2026-11-02 09:30 America/New_York is 14:30 UTC (EST started on 2026-11-01).
    downloader = RecordingDownloader(standard_frames())
    market = build_market(downloader)
    report = await market.download("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10))

    loaded = market.load("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10))
    assert [c.t for c in loaded.candles] == [*(session(d) for d in range(2, 7)), session(9)]
    assert loaded.candles[0].t == ms(2026, 11, 2, 14, 30)
    assert report.downloaded == 6
    assert report.gaps == []


async def test_ac1_prices_are_the_adjusted_recorded_bars() -> None:
    market = build_market(RecordingDownloader(standard_frames()))
    await market.download("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10))
    first = market.load("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10)).candles[0]

    # The first recorded row: Open 100, High 101, Low 99, Close 100, Volume 1,000,000.
    assert (first.o, first.h, first.l, first.c, first.v) == (100.0, 101.0, 99.0, 100.0, 1_000_000.0)


async def test_ac1_fingerprint_records_adjusted_prices() -> None:
    market = build_market(RecordingDownloader(standard_frames()))
    await market.download("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10))
    loaded = market.load("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10))

    assert loaded.fingerprint.startswith("adjusted:")


async def test_ac1_intraday_stamps_are_new_york_times_in_utc() -> None:
    # 2026-11-02 09:30 NY is 14:30 UTC; the recorded hourly bars run 09:30 to 15:30 NY.
    market = build_market(RecordingDownloader(standard_frames()))
    report = await market.download("SPY", "1h", ms(2026, 11, 2), ms(2026, 11, 6))
    loaded = market.load("SPY", "1h", ms(2026, 11, 2), ms(2026, 11, 6))

    assert report.downloaded == 20
    assert loaded.candles[0].t == ms(2026, 11, 2, 14, 30)
    assert loaded.candles[-1].t == ms(2026, 11, 5, 20, 30)  # 15:30 NY on 2026-11-05 (EST, UTC-5)


async def test_ac1_weekend_and_holiday_are_not_gaps_but_a_missing_session_hour_is() -> None:
    # The recording has no bars on Wed 2026-11-04 (a holiday here) or on the weekend, and lacks
    # the 12:30 NY bar on Tue 2026-11-03. Only that bar is a gap.
    market = build_market(RecordingDownloader(standard_frames()))
    report = await market.download("SPY", "1h", ms(2026, 11, 2), ms(2026, 11, 9))

    assert report.gaps == [(ms(2026, 11, 3, 17, 30), ms(2026, 11, 3, 18, 30))]


async def test_ac1_daily_weekend_and_holiday_gaps_are_not_reported() -> None:
    market = build_market(RecordingDownloader(standard_frames()))
    report = await market.download("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10))

    assert report.gaps == []


async def test_ac1_a_second_download_fetches_only_the_missing_range() -> None:
    downloader = RecordingDownloader(standard_frames())
    market = build_market(downloader)
    await market.download("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 6))
    assert len(downloader.calls) == 1

    await market.download("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10))

    # Stored up to 2026-11-05 14:30 UTC plus one day; the rest is 2026-11-06 14:30 UTC onwards.
    # Nights and weekends are not fetched, so the hole starts at the session open of 11-06.
    assert downloader.calls[-1][2] == ms(2026, 11, 6, 14, 30)
    assert len(downloader.calls) == 2
    await market.download("SPY", "1d", ms(2026, 11, 2), ms(2026, 11, 10))
    assert len(downloader.calls) == 2


def test_ac1_the_session_open_is_09_30_new_york_in_summer_too() -> None:
    # 2026-07-01 09:30 NY is 13:30 UTC on daylight saving time.
    from pandas import Timestamp

    from papertrading.adapters.outbound.market_data.yfinance_source import session_open_ms

    assert session_open_ms(Timestamp("2026-07-01")) == ms(2026, 7, 1, 13, 30)
    assert session_open_ms(Timestamp("2026-11-02")) == ms(2026, 11, 2, 14, 30)


@pytest.mark.parametrize(
    ("timeframe", "days"),
    [("1m", 7), ("5m", 60), ("15m", 60), ("1h", 730)],
)
async def test_ac2_a_start_beyond_the_limit_is_refused_before_any_fetch(
    timeframe: str, days: int
) -> None:
    downloader = RecordingDownloader(standard_frames())
    market = build_market(downloader)
    too_early = NOW - (days + 1) * DAY_MS

    with pytest.raises(DomainError) as raised:
        await market.download("SPY", timeframe, too_early, NOW)

    info = raised.value.info
    assert info.code == "invalid_request"
    assert info.location == "start"
    assert f"last {days} days" in (info.hint or "")
    assert downloader.calls == []


async def test_ac2_a_start_exactly_at_the_limit_is_allowed() -> None:
    downloader = RecordingDownloader({})
    market = build_market(downloader)

    await market.download("SPY", "1m", NOW - 7 * DAY_MS, NOW)

    assert len(downloader.calls) == 1


async def test_ac2_daily_has_no_limit() -> None:
    downloader = RecordingDownloader(standard_frames())
    market = build_market(downloader)

    await market.download("SPY", "1d", ms(2000, 1, 3), ms(2026, 11, 10))

    assert len(downloader.calls) == 1
