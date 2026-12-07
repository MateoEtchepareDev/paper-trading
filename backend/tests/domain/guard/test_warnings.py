"""F12 AC6 (domain part): each warning rule triggers, and the order is the one in the spec."""

from typing import Any

from papertrading.domain.guard.warnings import (
    UNCHECKED_WARNING,
    UNSEEN_DATA_WARNING,
    look_warning,
    run_warnings,
)
from papertrading.domain.metrics.report import Metrics
from papertrading.domain.metrics.trades import TradeStats


def stats(trades: int = 0, largest_win_share: float | None = None) -> TradeStats:
    return TradeStats(
        trades=trades,
        win_rate_pct=None,
        avg_win=None,
        avg_loss=None,
        win_loss_ratio=None,
        profit_factor=None,
        expectancy=None,
        largest_win=None,
        largest_loss=None,
        largest_win_pct_of_gross_profit=largest_win_share,
        largest_loss_pct_of_gross_loss=None,
        avg_bars_in_wins=None,
        avg_bars_in_losses=None,
        worst_losing_streak=0,
    )


def metrics(**overrides: Any) -> Metrics:
    base: dict[str, Any] = {
        "total_return_pct": 5.0,
        "final_equity": 10_500.0,
        "annual_return_pct": None,
        "buy_and_hold_return_pct": None,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "net_profit": 0.0,
        "fees_paid": 0.0,
        "max_run_up_pct": None,
        "monthly_returns": [],
        "yearly_returns": [],
        "annual_volatility_pct": None,
        "max_drawdown_pct": None,
        "max_drawdown_duration_bars": None,
        "max_drawdown_duration_days": None,
        "sharpe": None,
        "sortino": None,
        "calmar": None,
        "trades_all": stats(),
        "trades_long": stats(),
        "trades_short": stats(),
        "time_in_market_pct": None,
        "max_position_qty": 0.0,
        "max_position_value": 0.0,
        "outlier_trades": 0,
        "outlier_pnl": 0.0,
        "outlier_share_of_net_pct": None,
        "net_without_outliers": 0.0,
        "alpha_annual_pct": None,
        "beta": None,
        "correlation": None,
        "open_round_trip": None,
        "bars": 100,
        "start_time": None,
        "end_time": None,
    }
    base.update(overrides)
    return Metrics(**base)


def quiet(**overrides: Any) -> Metrics:
    """Metrics that trigger no rule: 40 trips, a clear t, no outliers, no dominant win."""
    values: dict[str, Any] = {
        "trades_all": stats(trades=40, largest_win_share=10.0),
        "t_stat": 3.5,
        "deflated_sharpe": 0.99,
        "attempts": 1,
        "net_profit": 500.0,
    }
    values.update(overrides)
    return metrics(**values)


def test_quiet_run_has_no_warnings_when_holdout_is_checked() -> None:
    assert run_warnings(quiet(), "checked", []) == []


def test_deflated_sharpe_below_95_percent_names_the_attempts() -> None:
    found = run_warnings(quiet(deflated_sharpe=0.41, attempts=12), "not_applicable", [])
    assert found == [
        "after 12 attempts on this data, the chance that the true Sharpe is above zero is 41%"
    ]


def test_one_attempt_is_written_in_the_singular() -> None:
    found = run_warnings(quiet(deflated_sharpe=0.5, attempts=1), "not_applicable", [])
    assert found[0].startswith("after 1 attempt on this data")


def test_deflated_sharpe_at_or_above_95_percent_is_quiet() -> None:
    assert run_warnings(quiet(deflated_sharpe=0.95, attempts=3), "checked", []) == []


def test_fewer_than_30_round_trips_is_weak_evidence() -> None:
    found = run_warnings(quiet(trades_all=stats(trades=12)), "checked", [])
    assert found == ["only 12 round trip(s); fewer than 30 is weak evidence"]


def test_outliers_that_carry_the_profit_are_named() -> None:
    found = run_warnings(
        quiet(net_profit=120.0, outlier_trades=2, net_without_outliers=-50.5), "checked", []
    )
    assert found == ["the profit comes from 2 outlier trade(s); without them the net is -50.50"]


def test_outliers_that_do_not_flip_the_net_are_quiet() -> None:
    assert run_warnings(quiet(outlier_trades=2, net_without_outliers=30.0), "checked", []) == []


def test_largest_win_over_half_the_gross_profit() -> None:
    found = run_warnings(quiet(trades_all=stats(trades=40, largest_win_share=63.0)), "checked", [])
    assert found == ["the largest win is 63% of the gross profit"]
    assert run_warnings(quiet(), "checked", []) == []


def test_small_t_statistic_with_30_trips_is_flagged() -> None:
    found = run_warnings(quiet(t_stat=1.3), "checked", [])
    assert found == ["the average trade is not clearly different from zero (t = 1.3)"]


def test_small_t_statistic_with_few_trips_is_not_flagged_by_t() -> None:
    found = run_warnings(quiet(t_stat=1.3, trades_all=stats(trades=20)), "checked", [])
    assert all("not clearly different" not in w for w in found)


def test_holdout_off_says_not_validated_on_unseen_data() -> None:
    assert run_warnings(quiet(), "off", []) == [UNSEEN_DATA_WARNING]


def test_holdout_on_and_unchecked_asks_for_the_holdout_check() -> None:
    assert run_warnings(quiet(), "unchecked", []) == [UNCHECKED_WARNING]


def test_operational_warnings_come_before_the_holdout_rule() -> None:
    found = run_warnings(quiet(), "unchecked", ["2 order(s) rejected"])
    assert found == ["2 order(s) rejected", UNCHECKED_WARNING]


def test_all_warnings_come_in_the_spec_order() -> None:
    everything = quiet(
        deflated_sharpe=0.2,
        attempts=9,
        trades_all=stats(trades=35, largest_win_share=80.0),
        t_stat=0.4,
        net_profit=100.0,
        outlier_trades=1,
        net_without_outliers=-20.0,
    )
    found = run_warnings(everything, "off", ["gap"])
    assert [w.split()[0] for w in found] == ["after", "the", "the", "the", "gap", "not"]
    assert found[-1] == UNSEEN_DATA_WARNING
    assert found[1].startswith("the profit comes from")
    assert found[2].startswith("the largest win")
    assert found[3].startswith("the average trade")


def test_no_metrics_only_gives_the_other_warnings() -> None:
    assert run_warnings(None, "unchecked", []) == [UNCHECKED_WARNING]


def test_look_warning_starts_from_the_second_look() -> None:
    assert look_warning(1) is None
    assert look_warning(2) == (
        "the holdout has been used 2 times; each look makes it less trustworthy"
    )


def test_a_clearly_negative_t_statistic_is_not_called_unclear() -> None:
    """t = -3.5 means the average trade is clearly below zero, not indistinguishable from it."""
    assert run_warnings(quiet(t_stat=-3.5), "checked", []) == []
    found = run_warnings(quiet(t_stat=-1.2), "checked", [])
    assert found == ["the average trade is not clearly different from zero (t = -1.2)"]
