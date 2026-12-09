"""F24 tester probes: DST and session times, half days, gaps, limits refused before any fetch,
backtest rules and annualisation by hand, refusals of live surfaces, the magnifier fetch on Yahoo
data, and index symbols. Hand values are in the comments. Product bugs are strict xfails."""

from datetime import date
from decimal import Decimal
from math import sqrt
from pathlib import Path
from statistics import fmean, pstdev
from typing import Any

import pandas as pd
import pytest

from application.f21_live_support import build_rig
from application.f24_support import (
    DAY_MS,
    NOW,
    FakeSandbox,
    RecordingDownloader,
    build_market,
    load_frame,
    ms,
    standard_frames,
)
from application.fakes import FakeClock
from application.test_f16_live import build as live_build
from application.test_f16_live import request as live_request
from application.test_f16_live import spot
from application.test_f21_ledger import REBALANCE_RAW
from application.test_f21_live import DCA_RAW, GRID_RAW
from papertrading.adapters.outbound.market_data.yfinance_source import (
    candles_from_frame,
    check_limit,
)
from papertrading.application.bots import BotService
from papertrading.application.market_data import MarketDataService, gaps_for
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRegistry, RunStatus
from papertrading.bots.params import DCA, GRID
from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.market.calendar import (
    NEW_YORK,
    days_per_year,
    periods_per_year,
    session_opens,
)
from papertrading.domain.market.stocks import LIVE_HINT, seed_symbols
from papertrading.domain.metrics.returns import period_returns
from papertrading.domain.models import Candle

HOUR = 3_600_000
MINUTE = 60_000


def daily_frame(days: list[date]) -> pd.DataFrame:
    """A Yahoo daily frame: a tz-naive index of dates, flat bars that pass the candle checks."""
    return bars_frame(pd.DatetimeIndex([pd.Timestamp(day) for day in days]))


def ny_frame(times: list[int]) -> pd.DataFrame:
    """A Yahoo intraday frame: New York timestamps, from UTC ms."""
    index = pd.DatetimeIndex(pd.to_datetime(times, unit="ms", utc=True)).tz_convert(NEW_YORK)
    return bars_frame(index)


def bars_frame(index: pd.DatetimeIndex) -> pd.DataFrame:
    count = len(index)
    return pd.DataFrame(
        {
            "Open": [100.0] * count,
            "High": [101.0] * count,
            "Low": [99.0] * count,
            "Close": [100.0] * count,
            "Volume": [1000.0] * count,
        },
        index=index,
    )


class OrderSession:
    """Sends the given orders on its first step and nothing after."""

    def __init__(self, orders: list[Any]) -> None:
        self._orders = orders
        self.params: dict[str, object] = {}
        self.warmup = 0

    async def step(self, candle: Candle, view: Any) -> tuple[list[Any], list[str]]:
        orders, self._orders = self._orders, []
        return orders, []

    async def close(self) -> None:
        return None


class OrderSandbox:
    def __init__(self, orders: list[Any]) -> None:
        self._orders = orders

    async def open(
        self,
        code: str,
        params: Any,
        symbol: Any,
        seed: int,
        warmup: Any,
        limits: Any,
    ) -> OrderSession:
        return OrderSession(list(self._orders))


def runner(market: MarketDataService, sandbox: Any) -> RunBacktest:
    return RunBacktest(market, sandbox, RunRegistry(), FakeClock(NOW).__call__)


def spy_request(
    timeframe: str = "1d",
    start: int = ms(2026, 11, 2),
    end: int = ms(2026, 11, 10),
    symbol: str = "SPY",
    **extra: Any,
) -> BacktestRequest:
    return BacktestRequest(
        code="builtin:buy_ten",
        symbol=symbol,
        timeframe=timeframe,
        start=start,
        end=end,
        initial_quote=Decimal("10000"),
        **extra,
    )


# 1. Time handling -----------------------------------------------------------------------------


def test_daily_candles_open_at_0930_new_york_in_utc_across_dst() -> None:
    # DST began 2026-03-08 and ended 2026-11-01. 2026-03-09 and 2026-10-30 are EDT (UTC-4):
    # 09:30 EDT is 13:30 UTC. 2026-11-02 is EST (UTC-5): 09:30 EST is 14:30 UTC.
    frame = daily_frame([date(2026, 11, 2), date(2026, 3, 9), date(2026, 10, 30)])
    candles = candles_from_frame(frame, "1d", 0, 2**53)
    assert [c.t for c in candles] == [
        ms(2026, 3, 9, 13, 30),
        ms(2026, 10, 30, 13, 30),
        ms(2026, 11, 2, 14, 30),
    ]


def test_intraday_stamps_are_new_york_wall_clock_across_dst() -> None:
    # 2026-10-30 15:30 EDT is 19:30 UTC. 2026-11-02 09:30 EST is 14:30 UTC, 10:30 EST is 15:30.
    stamps = [ms(2026, 10, 30, 19, 30), ms(2026, 11, 2, 14, 30), ms(2026, 11, 2, 15, 30)]
    candles = candles_from_frame(ny_frame(stamps), "1h", 0, 2**53)
    assert [c.t for c in candles] == stamps


def test_session_hours_across_dst_are_the_new_york_hours() -> None:
    # Oct 30 (EDT): 09:30 to 15:30 New York is 13:30 to 19:30 UTC, seven bars.
    # Nov 2 (EST): 14:30 to 20:30 UTC.
    oct_30 = session_opens(date(2026, 10, 30), "1h")
    nov_2 = session_opens(date(2026, 11, 2), "1h")
    assert len(oct_30) == 7
    assert oct_30[0] == ms(2026, 10, 30, 13, 30)
    assert oct_30[-1] == ms(2026, 10, 30, 19, 30)
    assert nov_2[0] == ms(2026, 11, 2, 14, 30)
    assert nov_2[-1] == ms(2026, 11, 2, 20, 30)


def test_hourly_series_across_dst_has_no_gap_and_a_missing_hour_is_one() -> None:
    times = session_opens(date(2026, 10, 30), "1h") + session_opens(date(2026, 11, 2), "1h")
    start, end = ms(2026, 10, 30, 13, 30), ms(2026, 11, 3)
    assert gaps_for(times, "1h", start, end, True) == []
    # Without Nov 2 10:30 EST (15:30 UTC): the gap runs to 11:30 EST (16:30 UTC).
    missing = [t for t in times if t != ms(2026, 11, 2, 15, 30)]
    assert gaps_for(missing, "1h", start, end, True) == [
        (ms(2026, 11, 2, 15, 30), ms(2026, 11, 2, 16, 30))
    ]


def test_half_day_after_thanksgiving_is_not_a_gap() -> None:
    # 2026-11-26 is Thanksgiving. On 2026-11-27 the 1h bars are 09:30, 10:30, 11:30, 12:30 (the
    # session ends at 13:00). Those are the whole session: no gap.
    half_day = [ms(2026, 11, 27, h, m, "NY") for h, m in ((9, 30), (10, 30), (11, 30), (12, 30))]
    full_day = session_opens(date(2026, 11, 25), "1h")
    times = full_day + half_day
    start, end = ms(2026, 11, 25, 9, 30, "NY"), ms(2026, 11, 28, 0, 0, "NY")
    assert gaps_for(times, "1h", start, end, True) == []


def test_christmas_eve_2026_is_a_half_day_hourly() -> None:
    # 2026-12-24 is a Thursday, a weekday: the session ends at 13:00 New York (EST, UTC-5), so the
    # hourly bars are 09:30, 10:30, 11:30 and 12:30 New York only.
    bars = session_opens(date(2026, 12, 24), "1h")
    assert bars == [
        ms(2026, 12, 24, 14, 30),
        ms(2026, 12, 24, 15, 30),
        ms(2026, 12, 24, 16, 30),
        ms(2026, 12, 24, 17, 30),
    ]
    times = session_opens(date(2026, 12, 23), "1h") + bars
    assert gaps_for(times, "1h", ms(2026, 12, 23, 9, 30, "NY"), ms(2026, 12, 25), True) == []


# 2. Gaps --------------------------------------------------------------------------------------


def test_weekend_and_holiday_daily_candles_are_not_gaps() -> None:
    # Nov 23, 24, 25, 27 and 30 present. Nov 26 (Thanksgiving) and the weekend have no candle.
    stamps = [ms(2026, 11, d, 9, 30, "NY") for d in (23, 24, 25, 27, 30)]
    start, end = ms(2026, 11, 23, 9, 30, "NY"), ms(2026, 12, 1)
    assert gaps_for(stamps, "1d", start, end, True) == []


def test_a_whole_missing_weekday_is_not_reported_as_a_gap() -> None:
    # Documents the design: a day with no candle at all is a holiday ("days without candles").
    # Nov 4 (a Wednesday) is missing from the daily series and is not reported.
    stamps = [ms(2026, 11, d, 9, 30, "NY") for d in (2, 3, 5, 6)]
    assert gaps_for(stamps, "1d", ms(2026, 11, 2), ms(2026, 11, 7), True) == []


def test_a_missing_hour_inside_the_session_is_a_gap() -> None:
    # Nov 2 full session minus 10:30 EST: the gap is [10:30, 11:30) New York.
    full = session_opens(date(2026, 11, 2), "1h")
    times = [t for t in full if t != ms(2026, 11, 2, 15, 30)]
    start, end = ms(2026, 11, 2, 9, 30, "NY"), ms(2026, 11, 3)
    assert gaps_for(times, "1h", start, end, True) == [
        (ms(2026, 11, 2, 15, 30), ms(2026, 11, 2, 16, 30))
    ]


def test_a_missing_last_hour_of_the_session_is_a_gap() -> None:
    # 15:30 EST missing: the last bar of the session is missing, the gap ends at 16:30 EST.
    full = session_opens(date(2026, 11, 2), "1h")
    times = full[:-1]
    start, end = ms(2026, 11, 2, 9, 30, "NY"), ms(2026, 11, 3)
    assert gaps_for(times, "1h", start, end, True) == [
        (ms(2026, 11, 2, 20, 30), ms(2026, 11, 2, 21, 30))
    ]


def test_fixture_spy_hourly_reports_the_missing_nov_3_1230_bar() -> None:
    # The recorded SPY 1h fixture has no 12:30 EST bar on 2026-11-03: that is one gap.
    frame = load_frame("spy_1h.csv")
    candles = candles_from_frame(frame, "1h", 0, 2**53)
    times = [c.t for c in candles]
    start, end = ms(2026, 11, 2, 9, 30, "NY"), ms(2026, 11, 6)
    assert gaps_for(times, "1h", start, end, True) == [
        (ms(2026, 11, 3, 12, 30, "NY"), ms(2026, 11, 3, 13, 30, "NY"))
    ]


# 3. Limits ------------------------------------------------------------------------------------


LIMITS = [
    ("1m", 7, "2026-12-01"),
    ("5m", 60, "2026-10-09"),
    ("15m", 60, "2026-10-09"),
    ("1h", 730, "2024-12-08"),
]


@pytest.mark.parametrize(("timeframe", "days", "earliest"), LIMITS)
def test_start_exactly_at_the_limit_is_allowed(timeframe: str, days: int, earliest: str) -> None:
    check_limit(timeframe, NOW - days * DAY_MS, NOW)  # no raise


@pytest.mark.parametrize(("timeframe", "days", "earliest"), LIMITS)
def test_start_one_minute_beyond_the_limit_is_refused(
    timeframe: str, days: int, earliest: str
) -> None:
    with pytest.raises(DomainError) as raised:
        check_limit(timeframe, NOW - days * DAY_MS - MINUTE, NOW)
    assert raised.value.info.code == "invalid_request"
    assert raised.value.info.location == "start"
    assert earliest in (raised.value.info.hint or "")


def test_the_hint_start_is_accepted_for_1m() -> None:
    # The 1m limit at NOW (2026-12-08 12:00 UTC) is 2026-12-01 12:00 UTC, and the hint names that
    # instant. It is accepted; the day's midnight before it is refused.
    check_limit("1m", ms(2026, 12, 1, 12), NOW)
    with pytest.raises(DomainError):
        check_limit("1m", ms(2026, 12, 1), NOW)


@pytest.mark.parametrize(("timeframe", "days", "earliest"), LIMITS)
async def test_service_refuses_beyond_the_limit_before_any_fetch(
    timeframe: str, days: int, earliest: str
) -> None:
    downloader = RecordingDownloader(standard_frames())
    market = build_market(downloader)
    with pytest.raises(DomainError) as raised:
        await market.download("SPY", timeframe, NOW - days * DAY_MS - MINUTE, NOW)
    assert raised.value.info.code == "invalid_request"
    assert downloader.calls == []


@pytest.mark.parametrize(("timeframe", "days", "earliest"), LIMITS)
async def test_service_fetches_at_the_limit(timeframe: str, days: int, earliest: str) -> None:
    downloader = RecordingDownloader(standard_frames())
    market = build_market(downloader)
    await market.download("SPY", timeframe, NOW - days * DAY_MS, NOW)
    assert len(downloader.calls) == 1


async def test_daily_has_no_limit() -> None:
    downloader = RecordingDownloader(standard_frames())
    market = build_market(downloader)
    await market.download("SPY", "1d", ms(1990, 1, 2), NOW)
    assert len(downloader.calls) == 1


async def test_1wk_is_refused_with_a_timeframe_error() -> None:
    # The lead drops 1wk from the spec: the timeframe table has no 1wk, so it is refused.
    market = build_market(RecordingDownloader({}))
    with pytest.raises(DomainError) as raised:
        await market.download("SPY", "1wk", ms(2026, 11, 2), ms(2026, 11, 30))
    assert raised.value.info.location == "timeframe"


async def test_a_truly_new_range_still_fetches_after_a_download() -> None:
    downloader = RecordingDownloader({("SPY", "1d"): daily_frame([date(2026, 11, 23)])})
    market = build_market(downloader)
    await market.download("SPY", "1d", ms(2026, 11, 23), ms(2026, 12, 1))
    assert len(downloader.calls) == 1
    await market.download("SPY", "1d", ms(2026, 11, 23), ms(2026, 12, 8))
    assert len(downloader.calls) == 2
    assert downloader.calls[-1][2:] == (ms(2026, 12, 1), ms(2026, 12, 8))


async def test_second_download_over_a_holiday_fetches_nothing() -> None:
    downloader = RecordingDownloader(
        {
            ("SPY", "1d"): daily_frame(
                [
                    date(2026, 11, 23),
                    date(2026, 11, 24),
                    date(2026, 11, 25),
                    date(2026, 11, 27),
                    date(2026, 11, 30),
                ]
            )
        }
    )
    market = build_market(downloader)
    await market.download("SPY", "1d", ms(2026, 11, 23), ms(2026, 12, 1))
    calls = len(downloader.calls)
    await market.download("SPY", "1d", ms(2026, 11, 23), ms(2026, 12, 1))
    assert len(downloader.calls) == calls


# 4. Backtest rules and annualisation ----------------------------------------------------------


async def test_fractional_quantity_2_7_shares_is_refused_on_spy_1d() -> None:
    # Lot size 1 share: 2.7 is not a whole multiple, so the order is rejected and nothing fills.
    market = build_market(RecordingDownloader(standard_frames()))
    order = {"side": "BUY", "type": "MARKET", "quantity": "2.7"}
    record = await runner(market, OrderSandbox([order])).execute(spy_request())
    assert record.fills == []
    assert [item.code for item in record.rejected] == [ErrorCode.FILTER_LOT_SIZE]


async def test_whole_shares_fill_on_spy_1d_with_zero_fee() -> None:
    # Two shares, zero fee (stock_zero is the default): one fill of quantity 2, commission 0.
    market = build_market(RecordingDownloader(standard_frames()))
    order = {"side": "BUY", "type": "MARKET", "quantity": "2"}
    record = await runner(market, OrderSandbox([order])).execute(spy_request())
    assert len(record.fills) == 1
    assert float(record.fills[0].qty) == pytest.approx(2.0)
    assert float(record.fills[0].commission) == 0.0


async def test_limit_price_off_the_cent_tick_is_refused_on_spy_1d() -> None:
    # Tick 0.01: 100.005 is not a multiple of the tick above the minimum price, so it is refused.
    market = build_market(RecordingDownloader(standard_frames()))
    order = {
        "side": "BUY",
        "type": "LIMIT",
        "quantity": "1",
        "price": "100.005",
        "time_in_force": "GTC",
    }
    record = await runner(market, OrderSandbox([order])).execute(spy_request())
    assert record.fills == []
    assert [item.code for item in record.rejected] == [ErrorCode.FILTER_PRICE]


async def test_one_share_at_fifty_cents_is_below_the_one_usd_minimum_on_spy_1d() -> None:
    # 1 share at 0.50 USD is 0.50 USD of notional, under the 1 USD minimum.
    market = build_market(RecordingDownloader(standard_frames()))
    order = {
        "side": "BUY",
        "type": "LIMIT",
        "quantity": "1",
        "price": "0.50",
        "time_in_force": "GTC",
    }
    record = await runner(market, OrderSandbox([order])).execute(spy_request())
    assert record.fills == []
    assert [item.code for item in record.rejected] == [ErrorCode.FILTER_MIN_NOTIONAL]


def test_periods_and_days_per_year_by_hand() -> None:
    # Stocks daily: 252 trading days. ETF hourly: 252 days x 7 bars (09:30 to 15:30 New York)
    # = 1764. Stock 15m: 252 x 26 bars (09:30 to 15:45) = 6552. Crypto hourly: 365 x 24 = 8760.
    assert periods_per_year("stock", "1d", DAY_MS) == 252.0
    assert periods_per_year("etf", "1h", HOUR) == 1764.0
    assert periods_per_year("stock", "15m", 15 * MINUTE) == 6552.0
    assert periods_per_year("crypto", "1h", HOUR) == 8760.0
    assert periods_per_year("crypto", "1d", DAY_MS) == 365.0
    assert days_per_year("index") == 252
    assert days_per_year("crypto") == 365


async def test_spy_hourly_sharpe_is_annualised_with_1764_periods() -> None:
    # 1764 periods a year, not 252: the annual Sharpe is the per-bar Sharpe times sqrt(1764).
    # sqrt(1764) / sqrt(252) = sqrt(7) = 2.6458, so the stored value is that much above the
    # 252-period annualisation of the same bars.
    market = build_market(RecordingDownloader(standard_frames()))
    record = await runner(market, FakeSandbox()).execute(
        spy_request(
            timeframe="1h",
            start=ms(2026, 11, 2, 9, 30, "NY"),
            end=ms(2026, 11, 6),
        )
    )
    assert record.status is RunStatus.DONE
    assert record.metrics is not None
    # The stored Sharpe uses the population standard deviation of the returns; the per-period
    # field uses the sample one (not compared here).
    returns = period_returns([float(point.equity) for point in record.equity_curve])
    per_period = fmean(returns) / pstdev(returns)
    sharpe = record.metrics.sharpe
    assert sharpe is not None
    assert sharpe == pytest.approx(per_period * sqrt(1764))
    assert sharpe / (per_period * sqrt(252)) == pytest.approx(sqrt(7))


# 5. Refusals ----------------------------------------------------------------------------------


@pytest.mark.parametrize("symbol", ["SPY", "^GSPC"])
async def test_live_run_on_a_yahoo_symbol_is_refused_and_reserves_nothing(
    tmp_path: Path, symbol: str
) -> None:
    h = await live_build(tmp_path)
    try:
        await h.control._ready()
        h.paper.symbols[symbol] = seed_symbols()[symbol]
        before = spot(h, "USDT")
        with pytest.raises(DomainError) as raised:
            await h.control.start(live_request(symbol=symbol))
        assert raised.value.info.code == "live_unavailable"
        assert raised.value.info.hint == LIVE_HINT
        assert spot(h, "USDT") == before == Decimal("1000")
    finally:
        await h.close()


@pytest.mark.parametrize("bot", ["grid", "dca"])
async def test_every_live_bot_on_a_yahoo_symbol_is_refused_with_the_hint(
    tmp_path: Path, bot: str
) -> None:
    # Rebalancing is an agent session (see the agent test below): BotService.rebalance_start
    # needs its agent service, which this rig does not wire.
    rig = build_rig(tmp_path, {})
    try:
        await rig.control._ready()
        rig.book.symbols["SPY"] = seed_symbols()["SPY"]
        before = rig.spot("USDT")
        with pytest.raises(DomainError) as raised:
            if bot == "grid":
                await rig.bots.start(GRID, GRID_RAW, "SPY", "1h", Decimal("400"))
            else:
                await rig.bots.start(DCA, DCA_RAW, "SPY", "1h", Decimal("1000"))
        assert raised.value.info.code == "live_unavailable"
        assert raised.value.info.hint == LIVE_HINT
        assert rig.spot("USDT") == before == Decimal("10000")
    finally:
        await rig.close()


async def test_rebalance_on_a_yahoo_target_is_refused_with_the_hint() -> None:
    # The rebalance trades coin+quote symbols: a Yahoo ticker SPYUSD is the target of coin SPY
    # against USD. Without the agent service the refusal is the Yahoo hint, as on other surfaces.
    market = build_market(RecordingDownloader({}))
    await market.add_yahoo_symbol("SPYUSD", "etf")
    bots = BotService(None, None, None, market)  # type: ignore[arg-type]
    raw = {
        **REBALANCE_RAW,
        "quote": "USD",
        "coins": [{"coin": "SPY", "allocation": "50"}, {"coin": "AAPL", "allocation": "50"}],
    }
    with pytest.raises(DomainError) as raised:
        await bots.rebalance_start(raw)
    assert raised.value.info.code == "live_unavailable"
    assert raised.value.info.hint == LIVE_HINT


async def test_agent_session_on_a_yahoo_symbol_is_refused_with_the_hint(tmp_path: Path) -> None:
    from application.f31_support import build as agents_build
    from papertrading.application.agents import KIND_TRADE, StartRequest

    h = await agents_build(tmp_path)
    try:
        await h.paper.ensure_started()
        h.paper.symbols["SPY"] = seed_symbols()["SPY"]
        h.paper.symbols["AAPL"] = seed_symbols()["AAPL"]
        before = h.paper.wallets.spot.balance("USDT").free
        with pytest.raises(DomainError) as raised:
            await h.agents.start(
                StartRequest(symbols=("SPY",), quote=Decimal("100"), kind=KIND_TRADE)
            )
        assert raised.value.info.code == "live_unavailable"
        assert raised.value.info.hint == LIVE_HINT
        assert h.paper.wallets.spot.balance("USDT").free == before
    finally:
        await h.close()


# 6. Magnifier and sweeps on Yahoo data -------------------------------------------------------


async def test_magnifier_1m_for_november_is_refused_outside_seven_days() -> None:
    # 2026-11-02 is 36 days before NOW: 1m candles for it cannot be fetched, and nothing is.
    downloader = RecordingDownloader(standard_frames())
    market = build_market(downloader)
    with pytest.raises(DomainError) as raised:
        await runner(market, FakeSandbox())._small_candles(
            "SPY", "1h", "1m", [ms(2026, 11, 2, 10, 30, "NY")]
        )
    assert raised.value.info.code == "invalid_request"
    assert downloader.calls == []


async def test_magnifier_1m_inside_seven_days_loads_the_sixty_minute_bars() -> None:
    # Now is 2026-12-05 12:00 UTC. The hour 2026-12-04 10:30 to 11:30 New York has 60 one-minute
    # bars in the recorded frame; they are the complete smaller candles of that hour.
    hour = ms(2026, 12, 4, 10, 30, "NY")
    minutes = [hour + i * MINUTE for i in range(60)]
    downloader = RecordingDownloader({("SPY", "1m"): ny_frame(minutes)})
    market = build_market(downloader, now=ms(2026, 12, 5, 12, 0))
    result = await runner(market, FakeSandbox())._small_candles("SPY", "1h", "1m", [hour])
    assert list(result) == [hour]
    assert len(result[hour]) == 60


# 7. Index symbols -----------------------------------------------------------------------------


async def test_index_is_registered_read_only_and_its_orders_are_not_trading() -> None:
    # The spec calls ^GSPC read-only. The code agrees: status INDEX, and a market order on it is
    # rejected with symbol_not_trading even in a backtest, so nothing fills.
    downloader = RecordingDownloader({("^GSPC", "1d"): load_frame("spy_1d.csv")})
    market = build_market(downloader)
    info = (await market.symbols())["^GSPC"]
    assert (info.status, info.asset_class, info.venue) == ("INDEX", "index", "yahoo")
    order = {"side": "BUY", "type": "MARKET", "quantity": "10"}
    record = await runner(market, OrderSandbox([order])).execute(spy_request(symbol="^GSPC"))
    assert record.status is RunStatus.DONE
    assert record.fills == []
    assert [item.code for item in record.rejected] == [ErrorCode.SYMBOL_NOT_TRADING]


async def test_plain_1h_backtest_is_not_limited_by_the_1m_rule() -> None:
    # Without the magnifier a 1h run over November 2026 needs no 1m candles, so the 7-day
    # limit of 1m does not apply to it.
    market = build_market(RecordingDownloader(standard_frames()))
    record = await runner(market, FakeSandbox()).execute(
        spy_request(timeframe="1h", start=ms(2026, 11, 2, 9, 30, "NY"), end=ms(2026, 11, 6))
    )
    assert record.status is RunStatus.DONE


async def test_the_last_day_is_not_remembered_so_late_yahoo_data_is_fetched_again() -> None:
    # Lead (F24): Yahoo data can arrive late, so the last 24 h before now are not marked as
    # fetched. NOW is 2026-12-08 12:00 UTC: the daily range ends at 12-08 00:00, and only up to
    # 12-07 00:00 is remembered. A second download fetches 12-07..12-08 again, and nothing older.
    downloader = RecordingDownloader({("SPY", "1d"): daily_frame([date(2026, 12, 1)])})
    market = build_market(downloader)
    await market.download("SPY", "1d", ms(2026, 12, 1), ms(2026, 12, 8))
    calls = len(downloader.calls)
    await market.download("SPY", "1d", ms(2026, 12, 1), ms(2026, 12, 8))
    assert len(downloader.calls) == calls + 1
    assert downloader.calls[-1][2:] == (ms(2026, 12, 7), ms(2026, 12, 8))
