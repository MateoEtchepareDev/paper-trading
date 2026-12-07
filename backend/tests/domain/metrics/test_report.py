import json

import pytest

from papertrading.domain.metrics import Metrics, MetricsInput, compute_metrics
from papertrading.domain.models import Fill, Side

from . import HOUR_MS, candles_from, fill

PPY = 365.0 * 24.0
BUY = Side.BUY
SELL = Side.SELL


def run(
    fills: list[Fill],
    closes: list[float],
    equity: list[float] | None = None,
    initial: float = 1000.0,
) -> Metrics:
    times = [index * HOUR_MS for index in range(len(closes))]
    values = equity if equity is not None else [initial] * len(closes)
    return compute_metrics(
        MetricsInput(
            equity=list(zip(times, values, strict=True)),
            candles=candles_from(times, closes),
            fills=fills,
            initial_equity=initial,
            periods_per_year=PPY,
        )
    )


def run_input(inp: MetricsInput) -> Metrics:
    return compute_metrics(inp)


def test_ac2_report_hand_values() -> None:
    # equity 1000 -> 1100 -> 1000 -> 1200; the buy at 1 h and sell at 2 h make +10 - 1 fees
    fills = [
        fill(HOUR_MS, BUY, "1", "100", commission="0.5"),
        fill(2 * HOUR_MS, SELL, "1", "110", commission="0.5"),
    ]
    closes = [1000.0, 1100.0, 1000.0, 1200.0]

    metrics = run(fills, closes, equity=closes)

    assert metrics.total_return_pct == pytest.approx(20.0, abs=1e-9)
    assert metrics.final_equity == pytest.approx(1200.0, abs=1e-9)
    assert metrics.net_profit == pytest.approx(200.0, abs=1e-9)
    assert metrics.buy_and_hold_return_pct == pytest.approx(20.0, abs=1e-9)
    assert metrics.fees_paid == pytest.approx(1.0, abs=1e-9)
    assert metrics.gross_profit == pytest.approx(9.0, abs=1e-9)
    assert metrics.gross_loss == pytest.approx(0.0, abs=1e-9)
    assert metrics.max_drawdown_pct == pytest.approx((1000.0 / 1100.0 - 1.0) * 100.0, abs=1e-9)
    assert metrics.max_drawdown_duration_bars == 1
    assert metrics.max_run_up_pct == pytest.approx(20.0, abs=1e-9)
    assert metrics.monthly_returns[0].return_pct == pytest.approx(20.0, abs=1e-9)
    assert metrics.yearly_returns[0].return_pct == pytest.approx(20.0, abs=1e-9)
    assert metrics.beta == pytest.approx(1.0, abs=1e-9)
    assert metrics.correlation == pytest.approx(1.0, abs=1e-9)
    assert metrics.alpha_annual_pct == pytest.approx(0.0, abs=1e-9)
    assert metrics.open_round_trip is None
    assert metrics.bars == 4
    assert metrics.start_time == 0
    assert metrics.end_time == 3 * HOUR_MS


def test_ac2_time_in_market_counts_candles_with_a_position() -> None:
    closes = [100.0, 100.0, 100.0, 100.0]

    entered = run([fill(HOUR_MS, BUY, "1", "100")], closes)
    round_trip = run([fill(HOUR_MS, BUY, "1", "100"), fill(2 * HOUR_MS, SELL, "1", "100")], closes)

    assert entered.time_in_market_pct == pytest.approx(75.0, abs=1e-9)
    assert round_trip.time_in_market_pct == pytest.approx(25.0, abs=1e-9)


def test_ac2_max_position_is_largest_absolute_size_and_value() -> None:
    fills = [
        fill(HOUR_MS, BUY, "1", "100"),
        fill(2 * HOUR_MS, BUY, "1", "110"),
        fill(3 * HOUR_MS, SELL, "2", "120"),
    ]

    metrics = run(fills, [100.0, 100.0, 100.0, 100.0])

    assert metrics.max_position_qty == pytest.approx(2.0, abs=1e-9)
    assert metrics.max_position_value == pytest.approx(220.0, abs=1e-9)


def test_ac4_long_and_short_are_reported_separately_and_all_matches_their_combination() -> None:
    fills = [
        fill(HOUR_MS, BUY, "1", "100"),
        fill(2 * HOUR_MS, SELL, "1", "110"),
        fill(3 * HOUR_MS, SELL, "1", "100"),
        fill(4 * HOUR_MS, BUY, "1", "90"),
        fill(5 * HOUR_MS, SELL, "1", "100"),
        fill(6 * HOUR_MS, BUY, "1", "105"),
    ]

    metrics = run(fills, [1000.0] * 7)

    assert metrics.trades_long.trades == 1
    assert metrics.trades_short.trades == 2
    assert metrics.trades_all.trades == 3
    assert metrics.trades_long.expectancy == pytest.approx(10.0, abs=1e-9)
    assert metrics.trades_short.expectancy == pytest.approx(2.5, abs=1e-9)
    assert metrics.trades_all.expectancy == pytest.approx(5.0, abs=1e-9)
    all_expectancy = metrics.trades_all.expectancy
    long_expectancy = metrics.trades_long.expectancy
    short_expectancy = metrics.trades_short.expectancy
    assert all_expectancy is not None
    assert long_expectancy is not None
    assert short_expectancy is not None
    assert all_expectancy * 3 == pytest.approx(long_expectancy * 1 + short_expectancy * 2, abs=1e-9)
    assert metrics.trades_all.largest_win == pytest.approx(10.0, abs=1e-9)
    assert metrics.trades_all.largest_loss == pytest.approx(-5.0, abs=1e-9)
    assert metrics.trades_long.largest_loss is None
    assert metrics.trades_short.largest_loss == pytest.approx(-5.0, abs=1e-9)


def test_ac3_no_trades_gives_none_for_trade_statistics() -> None:
    metrics = run([], [100.0, 101.0, 102.0])

    assert metrics.trades_all.trades == 0
    assert metrics.trades_all.win_rate_pct is None
    assert metrics.trades_all.profit_factor is None
    assert metrics.trades_all.expectancy is None
    assert metrics.open_round_trip is None
    assert metrics.time_in_market_pct == pytest.approx(0.0, abs=1e-9)


def test_ac3_flat_equity_gives_none_for_volatility_and_ratios() -> None:
    metrics = run([], [100.0] * 5, equity=[1000.0] * 5)

    assert metrics.annual_volatility_pct is None
    assert metrics.sharpe is None
    assert metrics.sortino is None
    assert metrics.max_drawdown_pct is None
    assert metrics.max_drawdown_duration_bars is None
    assert metrics.calmar is None
    assert metrics.max_run_up_pct is None
    assert metrics.total_return_pct == pytest.approx(0.0, abs=1e-9)


def test_ac3_single_candle_gives_none_for_period_statistics() -> None:
    metrics = run([], [100.0])

    assert metrics.annual_return_pct is None
    assert metrics.annual_volatility_pct is None
    assert metrics.sharpe is None
    assert metrics.beta is None
    assert metrics.monthly_returns == []
    assert metrics.bars == 1


def test_ac3_all_winning_trades_have_no_loss_statistics() -> None:
    fills = [
        fill(HOUR_MS, BUY, "1", "100"),
        fill(2 * HOUR_MS, SELL, "1", "110"),
        fill(3 * HOUR_MS, BUY, "1", "100"),
        fill(4 * HOUR_MS, SELL, "1", "120"),
    ]

    metrics = run(fills, [100.0] * 5)

    assert metrics.trades_all.trades == 2
    assert metrics.trades_all.avg_loss is None
    assert metrics.trades_all.profit_factor is None
    assert metrics.gross_loss == pytest.approx(0.0, abs=1e-9)


def test_ac3_no_drawdown_gives_none() -> None:
    metrics = run([], [100.0, 101.0, 102.0, 103.0], equity=[1000.0, 1010.0, 1020.0, 1030.0])

    assert metrics.max_drawdown_pct is None
    assert metrics.max_drawdown_duration_days is None
    assert metrics.calmar is None


def test_ac3_empty_input_gives_none_not_errors() -> None:
    metrics = run_input(
        MetricsInput(equity=[], candles=[], fills=[], initial_equity=1000.0, periods_per_year=PPY)
    )

    assert metrics.final_equity == pytest.approx(1000.0, abs=1e-9)
    assert metrics.time_in_market_pct is None
    assert metrics.start_time is None
    assert metrics.end_time is None
    assert metrics.annual_return_pct is None


def test_ac6_to_dict_is_json_serialisable_for_every_case() -> None:
    cases = [
        run([], []),
        run([], [100.0]),
        run([], [100.0] * 5, equity=[1000.0] * 5),
        run(
            [fill(HOUR_MS, BUY, "1", "100"), fill(2 * HOUR_MS, SELL, "1", "110")],
            [100.0, 100.0, 110.0],
            equity=[1000.0, 1010.0, 1020.0],
        ),
        run([fill(HOUR_MS, BUY, "1", "100")], [100.0, 90.0, 80.0], equity=[1000.0, 900.0, 800.0]),
    ]

    for metrics in cases:
        payload = metrics.to_dict()
        json.dumps(payload, allow_nan=False)


def test_ac6_to_dict_uses_snake_case_keys_and_nested_groups() -> None:
    payload = run([], [100.0, 101.0]).to_dict()

    assert "trades_all" in payload
    assert payload["trades_all"]["trades"] == 0
    assert "max_drawdown_pct" in payload
    assert payload["monthly_returns"][0]["month"] == 1
