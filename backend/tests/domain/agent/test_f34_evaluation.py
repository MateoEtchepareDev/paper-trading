"""F34 pure rules: direction, hit, P&L of fills, calibration, buy-and-hold, the sign test, the curve
metrics, the daily noise and the warnings. Every expected value is worked out by hand in a comment
and written here as a literal."""

from decimal import Decimal

import pytest

from papertrading.domain.agent.evaluation import (
    FLAT_BAND_PCT,
    HORIZON_1H_MS,
    HORIZON_4H_MS,
    bucket_of,
    buy_and_hold,
    curve_metrics,
    daily_noise_pct,
    direction_of,
    fills_pnl,
    floor_to,
    hit,
    move_pct,
    rate_of,
    warnings,
)
from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.metrics import risk
from papertrading.domain.metrics.returns import period_returns
from papertrading.domain.metrics.round_trips import Assets
from papertrading.domain.metrics.significance import sign_test_p_value
from papertrading.domain.models import Fill, Side

D = Decimal
MINUTE = 60_000
DAY = 86_400_000


def fill(side: Side, qty: str, quote: str, commission: str = "0", asset: str = "BTC") -> Fill:
    return Fill(
        trade_id=1,
        order_id=1,
        symbol="BTCUSDT",
        side=side,
        price=D(quote) / D(qty),
        qty=D(qty),
        quote_qty=D(quote),
        commission=D(commission),
        commission_asset=asset,
        is_maker=False,
        time=0,
    )


def test_horizons_are_one_and_four_hours() -> None:
    assert HORIZON_1H_MS == 3_600_000
    assert HORIZON_4H_MS == 14_400_000
    assert D("0.5") == FLAT_BAND_PCT
    assert floor_to(MINUTE * 10 + 2_000, MINUTE) == MINUTE * 10


def test_direction_of_each_action() -> None:
    # buy +1, sell -1, hold 0 (trade sessions)
    assert direction_of("buy", "trade", D("0"), []) == 1
    assert direction_of("sell", "trade", D("0"), []) == -1
    assert direction_of("hold", "trade", D("0"), []) == 0
    # cancel of a buy is a bet down, cancel of a sell a bet up
    assert direction_of("cancel", "trade", D("0"), [Side.BUY]) == -1
    assert direction_of("cancel", "trade", D("0"), [Side.SELL]) == 1
    assert direction_of("cancel", "trade", D("0"), []) == 0
    # adjust follows the net base quantity it placed
    assert direction_of("adjust", "trade", D("0.5"), []) == 1
    assert direction_of("adjust", "trade", D("-0.2"), []) == -1
    # supervisor: start and switch +1, stop -1, retune and hold 0
    assert direction_of("start", "supervise", D("0"), []) == 1
    assert direction_of("switch", "supervise", D("0"), []) == 1
    assert direction_of("stop", "supervise", D("0"), []) == -1
    assert direction_of("retune", "supervise", D("0"), []) == 0
    assert direction_of("hold", "supervise", D("0"), []) == 0


def test_hit_rule_and_flat_band() -> None:
    # 1 * 1.2 > 0 and -1 * -10 > 0 are hits; 1 * -0.3 and -1 * 0.3 are misses
    assert hit(1, D("1.2")) is True
    assert hit(-1, D("-10")) is True
    assert hit(1, D("-0.3")) is False
    assert hit(-1, D("0.3")) is False
    # a hold is right inside the band: |0.49| < 0.5; on the edge |0.5| is not inside
    assert hit(0, D("0.49")) is True
    assert hit(0, D("-0.49")) is True
    assert hit(0, D("0.5")) is False
    assert hit(0, D("-0.5")) is False


def test_move_pct_is_close_to_close_in_percent() -> None:
    # 110 / 100 - 1 = 0.10, so +10%; 99.5 / 100 - 1 = -0.005, so -0.5%
    assert move_pct(D("100"), D("110")) == D("10")
    assert move_pct(D("100"), D("99.5")) == D("-0.5")


def test_fills_pnl_hand_computed() -> None:
    # Bought 1 BTC for 100 USDT, no fee, marked at 110: cash -100, position +1 at 110 = +10
    assert fills_pnl([fill(Side.BUY, "1", "100")], "BTC", "USDT", D("110")) == D("10")
    # Bought 1 BTC for 100 USDT, 0.001 BTC fee, marked at 110: position 0.999 * 110 = 109.89,
    # cash -100, so +9.89
    assert fills_pnl([fill(Side.BUY, "1", "100", "0.001")], "BTC", "USDT", D("110")) == D("9.89")
    # Bought 1 BTC for 100 USDT with a 0.1 USDT fee, marked at 110: cash -100.1, position 110,
    # so +9.9
    assert fills_pnl([fill(Side.BUY, "1", "100", "0.1", "USDT")], "BTC", "USDT", D("110")) == D(
        "9.9"
    )
    # Sold 0.5 BTC for 50 USDT, marked at 90 (the position is now -0.5): cash +50 and -0.5 * 90,
    # so +5
    assert fills_pnl([fill(Side.SELL, "0.5", "50")], "BTC", "USDT", D("90")) == D("5")


def test_bucket_of_confidence() -> None:
    assert bucket_of(D("0.49")) == "below_0.5"
    assert bucket_of(D("0.5")) == "0.5_to_0.75"
    assert bucket_of(D("0.75")) == "0.5_to_0.75"
    assert bucket_of(D("0.76")) == "above_0.75"


def test_rate_of_counts_hits() -> None:
    rate = rate_of([True, False, True])
    assert (rate.hits, rate.count) == (2, 3)
    assert rate.pct == pytest.approx(200 / 3)
    assert rate_of([]).pct is None


def test_buy_and_hold_one_symbol_with_fees() -> None:
    # 1000 * (1 - 0.001)^2 * 110 / 100 = 1000 * 0.998001 * 1.1 = 1097.8011
    final = buy_and_hold(D("1000"), [D("0.001")], [(D("100"), D("110"))])
    assert final == D("1097.8011")


def test_buy_and_hold_splits_the_budget_equally() -> None:
    # Each half is 500. BTC: 500 * 0.998001 * 110 / 100 = 548.90055.
    # ALT: 500 * 0.998001 * 40 / 50 = 399.2004. Total 948.10095.
    final = buy_and_hold(
        D("1000"), [D("0.001"), D("0.001")], [(D("100"), D("110")), (D("50"), D("40"))]
    )
    assert final == D("948.10095")


def test_sign_test_two_sided_exact() -> None:
    # 7 hits of 10: the tail P(X <= 3) = (1 + 10 + 45 + 120) / 1024 = 176 / 1024,
    # doubled = 352 / 1024 = 0.34375
    assert sign_test_p_value(7, 10) == pytest.approx(0.34375)
    # 5 of 10 is the centre: the p-value is 1
    assert sign_test_p_value(5, 10) == pytest.approx(1.0)
    # 10 of 10: the tail is C(10, 0) = 1, doubled over 1024 = 2 / 1024
    assert sign_test_p_value(10, 10) == pytest.approx(2 / 1024)
    assert sign_test_p_value(0, 0) is None


def test_curve_metrics_match_f07_on_the_same_curve() -> None:
    # Four points an hour apart: 100 -> 110 -> 99 -> 108.9. Returns +10%, -10%, +10%.
    # Max drawdown: from the peak 110 to 99 is -11 / 110 = -10%.
    values = [D("100"), D("110"), D("99"), D("108.9")]
    points = [EquityPoint(i * 3_600_000, v) for i, v in enumerate(values)]
    got = curve_metrics(points, [], D("100"), 3_600_000, {})
    times = [p.time for p in points]
    floats = [float(v) for v in values]
    returns = period_returns(floats)
    per_year = 365 * DAY / 3_600_000
    assert got.total_return_pct == pytest.approx(8.9)  # 108.9 / 100 - 1
    assert got.sharpe == risk.sharpe(returns, 0.0, per_year)
    assert got.sortino == risk.sortino(returns, 0.0, per_year)
    drawdown = risk.max_drawdown(times, floats)
    assert drawdown is not None
    # F07 reports the drawdown as a negative percent: -10
    assert got.max_drawdown_pct == drawdown.max_pct == pytest.approx(-10.0)
    assert got.days == pytest.approx(3 / 24)


def test_curve_metrics_round_trips_and_exposure_per_symbol() -> None:
    # Buy 1 at 100 at time 0 and sell 1 at 110 at time 1 h, over five hourly points (no fees).
    # One winning round trip of +10 USDT. A position is held only at the first point (the sell
    # lands on the second): 1 of 5 points, 20%.
    points = [
        EquityPoint(i * 3_600_000, D(v)) for i, v in enumerate(["100", "105", "110", "110", "110"])
    ]
    fills = [
        Fill(1, 1, "BTCUSDT", Side.BUY, D("100"), D("1"), D("100"), D("0"), "USDT", False, 0),
        Fill(
            2, 2, "BTCUSDT", Side.SELL, D("110"), D("1"), D("110"), D("0"), "USDT", False, 3_600_000
        ),
    ]
    got = curve_metrics(points, fills, D("100"), 3_600_000, {"BTCUSDT": Assets("BTC", "USDT")})
    assert got.win_rate_pct == pytest.approx(100.0)
    assert got.profit_factor is None  # no losing trade: the ratio has no denominator
    assert got.exposure_pct == pytest.approx(20.0)


def test_daily_noise_is_one_standard_error_of_the_total() -> None:
    # Day-end values 100, 110, 99: daily returns +10% and -10%. Their sample deviation is
    # sqrt(0.02); times sqrt(2) days gives 0.2, so the noise is 20%.
    points = [
        EquityPoint(0, D("100")),
        EquityPoint(DAY - 1, D("100")),
        EquityPoint(DAY, D("110")),
        EquityPoint(2 * DAY - 1, D("110")),
        EquityPoint(2 * DAY, D("99")),
    ]
    assert daily_noise_pct(points) == pytest.approx(20.0)
    assert daily_noise_pct(points[:2]) is None


def test_warning_at_29_and_30_scored_decisions() -> None:
    assert warnings(29, 5.0, None, None, 0) == ["29 decisions: too few to tell skill from luck"]
    assert warnings(30, 5.0, None, None, 0) == []


def test_warning_at_2_9_and_3_days() -> None:
    assert warnings(None, 2.9, None, None, 0) == ["2.9 days of forward data: too few to judge"]
    assert warnings(None, 2.96, None, None, 0) == ["2.9 days of forward data: too few to judge"]
    assert warnings(None, 3.0, None, None, 0) == []


def test_warning_excess_inside_and_outside_the_noise() -> None:
    inside = warnings(None, 5.0, 0.4, 1.0, 0)
    assert inside == ["beats buy-and-hold by 0.40%, inside the noise (one standard error is 1.00%)"]
    assert warnings(None, 5.0, 1.5, 1.0, 0) == []
    trailing = warnings(None, 5.0, -0.4, 1.0, 0)
    assert trailing[0].startswith("trails buy-and-hold by 0.40%, inside the noise")


def test_warning_counts_missing_outcomes() -> None:
    assert warnings(None, 5.0, None, None, 2) == ["2 decision outcome(s) have missing candles"]
