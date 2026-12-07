from datetime import UTC, datetime

import pytest

from papertrading.domain.metrics.returns import (
    cagr_pct,
    max_run_up_pct,
    monthly_returns,
    pct_change,
    period_returns,
    yearly_returns,
)

from . import DAY_MS


def utc_ms(year: int, month: int, day: int, hour: int = 0) -> int:
    return int(datetime(year, month, day, hour, tzinfo=UTC).timestamp() * 1000)


def test_ac2_period_returns_by_hand() -> None:
    returns = period_returns([100.0, 110.0, 99.0])

    assert returns == pytest.approx([0.1, -0.1], abs=1e-9)


def test_ac2_total_return_by_hand() -> None:
    assert pct_change(100.0, 99.0) == pytest.approx(-1.0, abs=1e-9)


def test_ac3_pct_change_from_zero_is_none() -> None:
    assert pct_change(0.0, 5.0) is None


def test_ac2_cagr_by_hand() -> None:
    assert cagr_pct(100.0, 200.0, 0, 365 * DAY_MS, 365.0) == pytest.approx(100.0, abs=1e-9)
    assert cagr_pct(100.0, 400.0, 0, 730 * DAY_MS, 365.0) == pytest.approx(100.0, abs=1e-9)


def test_ac3_cagr_over_zero_time_is_none() -> None:
    assert cagr_pct(100.0, 200.0, 5, 5, 365.0) is None


def test_ac2_max_run_up_by_hand() -> None:
    # Running low 80, then 150: 150 / 80 - 1 = 87.5 %, larger than 120 / 80 - 1 = 50 %.
    assert max_run_up_pct([100.0, 80.0, 120.0, 90.0, 150.0]) == pytest.approx(87.5, abs=1e-9)


def test_ac3_max_run_up_none_when_equity_never_rises() -> None:
    assert max_run_up_pct([100.0, 90.0, 80.0]) is None


def test_ac5_monthly_returns_compound_across_month_boundary() -> None:
    times = [
        utc_ms(2024, 1, 30, 12),
        utc_ms(2024, 1, 31, 23),
        utc_ms(2024, 2, 1),
        utc_ms(2024, 2, 1, 1),
    ]
    values = [100.0, 110.0, 121.0, 133.1]

    months = monthly_returns(times, period_returns(values))

    assert [(m.year, m.month) for m in months] == [(2024, 1), (2024, 2)]
    assert months[0].return_pct == pytest.approx(10.0, abs=1e-9)
    assert months[1].return_pct == pytest.approx(21.0, abs=1e-9)


def test_ac5_yearly_returns_compound_across_year_boundary() -> None:
    times = [utc_ms(2023, 12, 31, 22), utc_ms(2023, 12, 31, 23), utc_ms(2024, 1, 1)]
    values = [100.0, 110.0, 99.0]

    returns = period_returns(values)
    years = yearly_returns(times, returns)
    months = monthly_returns(times, returns)

    assert [y.year for y in years] == [2023, 2024]
    assert years[0].return_pct == pytest.approx(10.0, abs=1e-9)
    assert years[1].return_pct == pytest.approx(-10.0, abs=1e-9)
    assert [(m.year, m.month) for m in months] == [(2023, 12), (2024, 1)]
    assert months[1].return_pct == pytest.approx(-10.0, abs=1e-9)
