"""F30 AC1: the indicators match NumPy and pandas references to 1e-9 relative on 1,000 candles, and
short histories give None (shown as n/a)."""

import numpy as np
import pandas as pd
import pytest

from domain.agent.synthetic import arrays, candles
from papertrading.domain.agent import indicators

N = 1_000
REL = 1e-9


@pytest.fixture(scope="module")
def data() -> dict[str, np.ndarray]:
    return arrays(N)


@pytest.fixture(scope="module")
def series() -> list[float]:
    return [c.c for c in candles(N)]


def test_ema_matches_pandas_ewm(data: dict[str, np.ndarray], series: list[float]) -> None:
    for period in (20, 50, 200):
        reference = pd.Series(data["c"]).ewm(span=period, adjust=False).mean().iloc[-1]
        assert indicators.ema(series, period) == pytest.approx(float(reference), rel=REL)


def test_ema_is_none_until_enough_values(series: list[float]) -> None:
    assert indicators.ema(series[:150], 200) is None
    assert indicators.ema(series[:200], 200) is not None


def _wilder(values: np.ndarray, period: int) -> float:
    avg = float(values[:period].mean())
    for value in values[period:]:
        avg = (avg * (period - 1) + float(value)) / period
    return avg


def test_rsi_matches_a_wilder_reference(data: dict[str, np.ndarray], series: list[float]) -> None:
    changes = np.diff(data["c"])
    gain = _wilder(np.maximum(changes, 0.0), 14)
    loss = _wilder(np.maximum(-changes, 0.0), 14)
    reference = 100.0 - 100.0 / (1.0 + gain / loss)
    assert indicators.rsi(series, 14) == pytest.approx(reference, rel=REL)


def test_rsi_is_none_with_too_few_candles(series: list[float]) -> None:
    assert indicators.rsi(series[:14], 14) is None


def test_macd_matches_pandas(data: dict[str, np.ndarray], series: list[float]) -> None:
    close = pd.Series(data["c"])
    line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    signal = line.iloc[25:].ewm(span=9, adjust=False).mean().iloc[-1]
    result = indicators.macd(series)
    assert result is not None
    assert result.line == pytest.approx(float(line.iloc[-1]), rel=REL)
    assert result.signal == pytest.approx(float(signal), rel=REL)
    assert result.histogram == pytest.approx(float(line.iloc[-1] - signal), rel=REL)


def test_macd_is_none_until_the_signal_has_nine_values() -> None:
    assert indicators.macd([float(i) for i in range(33)]) is None
    assert indicators.macd([float(i) for i in range(34)]) is not None


def test_atr_matches_a_wilder_reference(data: dict[str, np.ndarray]) -> None:
    rows = candles(N)
    prev_close = np.concatenate([[data["o"][0]], data["c"][:-1]])
    true_range = np.maximum.reduce(
        [data["h"] - data["l"], np.abs(data["h"] - prev_close), np.abs(data["l"] - prev_close)]
    )
    reference = _wilder(true_range[1:], 14)
    assert indicators.atr(rows, 14) == pytest.approx(reference, rel=REL)


def test_atr_is_none_with_too_few_candles() -> None:
    assert indicators.atr(candles(14), 14) is None


def test_bollinger_width_matches_numpy(data: dict[str, np.ndarray], series: list[float]) -> None:
    window = data["c"][-20:]
    reference = 2 * 2.0 * float(np.std(window, ddof=0)) / float(window.mean()) * 100.0
    assert indicators.bollinger_width_pct(series, 20, 2.0) == pytest.approx(reference, rel=REL)


def test_volume_ratio_matches_numpy(data: dict[str, np.ndarray]) -> None:
    reference = float(data["v"][-1] / data["v"][-20:].mean())
    assert indicators.volume_ratio(list(data["v"]), 20) == pytest.approx(reference, rel=REL)


def test_trend_rules() -> None:
    assert indicators.trend(101.0, 100.0, 102.0) == "up"
    assert indicators.trend(99.0, 100.0, 98.0) == "down"
    assert indicators.trend(101.0, 100.0, 100.5) == "flat"
    assert indicators.trend(None, 100.0, 100.0) is None


def test_levels_use_the_prior_day_and_the_seven_day_range() -> None:
    days = candles(10, step_ms=86_400_000)
    found = indicators.levels(days)
    assert found is not None
    assert found.prior_day_high == days[-1].h and found.prior_day_low == days[-1].l
    assert found.week_high == max(d.h for d in days[-7:])
    assert found.week_low == min(d.l for d in days[-7:])
