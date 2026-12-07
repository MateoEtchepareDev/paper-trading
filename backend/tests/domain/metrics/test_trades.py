from typing import Literal

import pytest

from papertrading.domain.metrics.round_trips import RoundTrip
from papertrading.domain.metrics.trades import concentration, trade_stats


def trip(pnl: float, bars: int = 1, direction: Literal["long", "short"] = "long") -> RoundTrip:
    return RoundTrip(
        direction=direction,
        entry_time=0,
        exit_time=bars,
        entry_price=100.0,
        exit_price=100.0 + pnl,
        max_qty=1.0,
        pnl=pnl,
        return_pct=pnl,
        fees=0.0,
        bars=bars,
    )


def test_ac2_trade_statistics_by_hand() -> None:
    trips = [trip(10.0, 4), trip(-5.0, 2), trip(20.0, 6), trip(-5.0, 2), trip(-5.0, 3)]

    stats = trade_stats(trips)

    assert stats.trades == 5
    assert stats.win_rate_pct == pytest.approx(40.0, abs=1e-9)
    assert stats.avg_win == pytest.approx(15.0, abs=1e-9)
    assert stats.avg_loss == pytest.approx(-5.0, abs=1e-9)
    assert stats.win_loss_ratio == pytest.approx(3.0, abs=1e-9)
    # gross profit 30, gross loss -15
    assert stats.profit_factor == pytest.approx(2.0, abs=1e-9)
    assert stats.expectancy == pytest.approx(3.0, abs=1e-9)
    assert stats.largest_win == pytest.approx(20.0, abs=1e-9)
    assert stats.largest_loss == pytest.approx(-5.0, abs=1e-9)
    assert stats.largest_win_pct_of_gross_profit == pytest.approx(20.0 / 30.0 * 100, abs=1e-9)
    assert stats.largest_loss_pct_of_gross_loss == pytest.approx(5.0 / 15.0 * 100, abs=1e-9)
    assert stats.avg_bars_in_wins == pytest.approx(5.0, abs=1e-9)
    assert stats.avg_bars_in_losses == pytest.approx(7.0 / 3.0, abs=1e-9)
    # win, loss, win, loss, loss
    assert stats.worst_losing_streak == 2


def test_ac3_no_trades_gives_none_not_errors() -> None:
    stats = trade_stats([])

    assert stats.trades == 0
    assert stats.win_rate_pct is None
    assert stats.avg_win is None
    assert stats.avg_loss is None
    assert stats.win_loss_ratio is None
    assert stats.profit_factor is None
    assert stats.expectancy is None
    assert stats.largest_win is None
    assert stats.largest_loss is None
    assert stats.avg_bars_in_wins is None
    assert stats.avg_bars_in_losses is None
    assert stats.worst_losing_streak == 0


def test_ac3_all_winning_trades_have_no_loss_statistics() -> None:
    stats = trade_stats([trip(10.0), trip(5.0, 3)])

    assert stats.win_rate_pct == pytest.approx(100.0, abs=1e-9)
    assert stats.avg_loss is None
    assert stats.win_loss_ratio is None
    assert stats.profit_factor is None
    assert stats.largest_loss is None
    assert stats.largest_loss_pct_of_gross_loss is None
    assert stats.avg_bars_in_losses is None
    assert stats.worst_losing_streak == 0


def test_ac2_outlier_by_hand() -> None:
    # mean 10.9, population standard deviation 29.70; with sigma 2 the 100 is an outlier
    trips = [trip(1.0) for _ in range(9)] + [trip(100.0)]

    result = concentration(trips, sigma=2.0)

    assert result.outlier_trades == 1
    assert result.outlier_pnl == pytest.approx(100.0, abs=1e-9)
    assert result.outlier_share_of_net_pct == pytest.approx(100.0 / 109.0 * 100.0, abs=1e-9)
    assert result.net_without_outliers == pytest.approx(9.0, abs=1e-9)


def test_ac2_fewer_than_five_trades_have_no_outliers() -> None:
    result = concentration([trip(1.0), trip(1.0), trip(1.0), trip(100.0)], sigma=1.0)

    assert result.outlier_trades == 0
    assert result.outlier_pnl == pytest.approx(0.0, abs=1e-9)
    assert result.net_without_outliers == pytest.approx(103.0, abs=1e-9)


def test_ac3_no_spread_has_no_outliers_and_no_net_share() -> None:
    flat = concentration([trip(5.0) for _ in range(5)], sigma=3.0)
    empty = concentration([], sigma=3.0)

    assert flat.outlier_trades == 0
    assert flat.outlier_share_of_net_pct == pytest.approx(0.0, abs=1e-9)
    assert empty.outlier_share_of_net_pct is None
    assert empty.net_without_outliers == pytest.approx(0.0, abs=1e-9)
