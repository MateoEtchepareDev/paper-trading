"""F24 AC3 (backtest part): buy and hold on SPY 1d from the recorded fixture, with fills, fees and
metrics checked against hand values; the 252 and 365 day annualisation."""

from decimal import Decimal
from statistics import fmean, pstdev

import pytest
from domain.fixtures import BTCUSDT

from application.f24_support import (
    NOW,
    FakeSandbox,
    RecordingDownloader,
    build_market,
    ms,
    standard_frames,
)
from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from papertrading.application.market_data import MarketDataService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRecord, RunRegistry, RunStatus
from papertrading.domain.market.stocks import stock_fee
from papertrading.domain.metrics.returns import period_returns
from papertrading.domain.models import Candle


def backtest(market: MarketDataService) -> RunBacktest:
    return RunBacktest(market, FakeSandbox(), RunRegistry(), FakeClock(NOW).__call__)


def spy_request() -> BacktestRequest:
    return BacktestRequest(
        code="builtin:buy_ten",
        symbol="SPY",
        timeframe="1d",
        start=ms(2026, 11, 2),
        end=ms(2026, 11, 10),
        initial_quote=Decimal("10000"),
    )


def annual_sharpe_from_equity(record: RunRecord, periods: int) -> float:
    """Mean over population standard deviation of the equity period returns, times sqrt(periods)."""
    returns = period_returns([float(point.equity) for point in record.equity_curve])
    return fmean(returns) / pstdev(returns) * periods**0.5


async def test_ac3_buy_and_hold_fills_and_equity_on_spy_1d() -> None:
    # The buy is sent on 2026-11-02 and fills at the next open (11-03, the fill
    # is the open of 11-03, 100.0) plus 2 bps slippage: 100 * 1.0002 = 100.02. Ten shares cost
    # 1000.2 USD, leaving 8999.8 USD. Zero fee.
    market = build_market(RecordingDownloader(standard_frames()))
    record = await backtest(market).execute(spy_request())

    assert record.status is RunStatus.DONE
    assert len(record.fills) == 1
    assert float(record.fills[0].price) == pytest.approx(100.02)
    assert float(record.fills[0].qty) == pytest.approx(10.0)
    assert float(record.fills[0].commission) == 0.0
    # Equity at each close: 10000, then 8999.8 + 10 * close for the 5 bars after the fill.
    equity = [float(point.equity) for point in record.equity_curve]
    assert equity == pytest.approx([10000.0, 10019.8, 10009.8, 9989.8, 10039.8, 10049.8])


async def test_ac3_bps_fee_is_taken_in_shares_and_lowers_the_equity() -> None:
    # Taker 10 bps: the fee is 10 * 0.001 = 0.01 shares, so 9.99 shares are held.
    # Equity at the last close: 8999.8 + 9.99 * 105 = 10048.75.
    market = build_market(
        RecordingDownloader(standard_frames()), fee=stock_fee("stock_bps", Decimal("10"))
    )
    record = await backtest(market).execute(spy_request())

    assert float(record.fills[0].commission) == pytest.approx(0.01)
    assert float(record.equity_curve[-1].equity) == pytest.approx(10048.75)


async def test_ac3_sharpe_on_spy_is_annualised_with_252_days() -> None:
    # Period returns of the equity curve (zero fee):
    #   0.00198, -0.00099802, -0.00199800, 0.00500511, 0.00099602. Mean 0.00099702.
    #   Population standard deviation sqrt(29.98143e-6 / 5) = 0.00244871.
    #   Per-period Sharpe 0.00099702 / 0.00244871 = 0.40716. Times sqrt(252) = 15.87451: 6.4635.
    market = build_market(RecordingDownloader(standard_frames()))
    record = await backtest(market).execute(spy_request())

    assert record.metrics is not None
    assert record.metrics.sharpe == pytest.approx(6.4635, rel=1e-3)
    assert record.metrics.sharpe == pytest.approx(annual_sharpe_from_equity(record, 252), rel=1e-9)


async def test_ac3_the_same_path_on_crypto_is_annualised_with_365_days() -> None:
    # The same six bars as candles on BTCUSDT at midnight UTC. The Sharpe uses sqrt(365), not
    # sqrt(252): the same per-period value times sqrt(365) / sqrt(252) = 1.2034 higher.
    prices = [
        (100, 101, 99, 100),
        (100, 103, 99, 102),
        (102, 104, 101, 101),
        (101, 102, 98, 99),
        (99, 105, 99, 104),
        (104, 106, 103, 105),
    ]
    days = [2, 3, 4, 5, 6, 9]
    candles = [
        Candle(t=ms(2026, 11, d), o=float(o), h=float(h), l=float(lo), c=float(c), v=1.0)
        for d, (o, h, lo, c) in zip(days, prices, strict=True)
    ]
    source = FakeSource({"BTCUSDT": BTCUSDT}, NOW)
    source.add("BTCUSDT", "1d", candles)
    market = MarketDataService(source, MemoryCandleStore(), MemorySymbolStore(), FakeClock(NOW))
    record = await backtest(market).execute(
        BacktestRequest(
            code="builtin:buy_ten",
            symbol="BTCUSDT",
            timeframe="1d",
            start=ms(2026, 11, 2),
            end=ms(2026, 11, 10),
        )
    )

    assert record.metrics is not None
    assert record.metrics.sharpe == pytest.approx(annual_sharpe_from_equity(record, 365), rel=1e-9)
