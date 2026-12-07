import pytest

from papertrading.domain.metrics.round_trips import build_round_trips
from papertrading.domain.models import Side

from . import HOUR_MS, fill

TIMES = [1000, 2000, 3000, 4000, 5000]
BUY = Side.BUY
SELL = Side.SELL


def test_ac1_scale_in_and_out_long() -> None:
    fills = [
        fill(1000, BUY, "1", "100", commission="0.1"),
        fill(2000, BUY, "1", "110", commission="0.2"),
        fill(3000, SELL, "2", "120", commission="0.3"),
    ]

    closed, open_rt = build_round_trips(fills, TIMES)

    assert open_rt is None
    assert len(closed) == 1
    trip = closed[0]
    assert trip.direction == "long"
    assert trip.entry_time == 1000
    assert trip.exit_time == 3000
    assert trip.entry_price == pytest.approx(105.0, abs=1e-9)
    assert trip.exit_price == pytest.approx(120.0, abs=1e-9)
    assert trip.max_qty == pytest.approx(2.0, abs=1e-9)
    assert trip.fees == pytest.approx(0.6, abs=1e-9)
    assert trip.pnl == pytest.approx(29.4, abs=1e-9)
    assert trip.return_pct == pytest.approx(14.0, abs=1e-9)
    assert trip.bars == 2


def test_ac1_partial_reduce_then_full_exit() -> None:
    fills = [
        fill(1000, BUY, "2", "100"),
        fill(2000, SELL, "1", "110"),
        fill(3000, SELL, "1", "130", commission="0.5"),
    ]

    closed, open_rt = build_round_trips(fills, TIMES)

    assert open_rt is None
    trip = closed[0]
    assert trip.exit_price == pytest.approx(120.0, abs=1e-9)
    assert trip.pnl == pytest.approx(39.5, abs=1e-9)
    assert trip.return_pct == pytest.approx(19.75, abs=1e-9)
    assert trip.max_qty == pytest.approx(2.0, abs=1e-9)
    assert trip.bars == 2


def test_ac1_fee_in_base_asset_is_valued_at_fill_price() -> None:
    # buy 1 @100 with 0.001 BTC fee: 0.999 BTC is held, so the SELL closes the trip with 0.999
    fills = [
        fill(1000, BUY, "1", "100", commission="0.001", commission_asset="BTC"),
        fill(2000, SELL, "0.999", "110", commission="0.11"),
    ]

    closed, open_rt = build_round_trips(fills, TIMES)

    assert open_rt is None
    assert len(closed) == 1
    assert closed[0].max_qty == pytest.approx(0.999, abs=1e-9)
    assert closed[0].fees == pytest.approx(0.21, abs=1e-9)  # 0.001 * 100 + 0.11
    assert closed[0].pnl == pytest.approx(9.78, abs=1e-9)  # 109.89 - 99.9 - 0.21


def test_ac1_fee_in_bnb_uses_bnb_price() -> None:
    fills = [
        fill(1000, BUY, "1", "100", commission="0.01", commission_asset="BNB"),
        fill(2000, SELL, "1", "110", commission="0.01", commission_asset="BNB"),
    ]

    with_price, _ = build_round_trips(fills, TIMES, bnb_price=300.0)
    without_price, _ = build_round_trips(fills, TIMES, bnb_price=None)

    assert with_price[0].fees == pytest.approx(6.0, abs=1e-9)
    assert with_price[0].pnl == pytest.approx(4.0, abs=1e-9)
    assert without_price[0].fees == pytest.approx(0.0, abs=1e-9)
    assert without_price[0].pnl == pytest.approx(10.0, abs=1e-9)


def test_ac1_position_still_open_at_end_is_valued_at_last_fill() -> None:
    fills = [
        fill(1000, BUY, "1", "100"),
        fill(2000, SELL, "0.5", "110"),
    ]

    closed, open_rt = build_round_trips(fills, TIMES)

    assert closed == []
    assert open_rt is not None
    assert open_rt.direction == "long"
    assert open_rt.entry_price == pytest.approx(100.0, abs=1e-9)
    assert open_rt.exit_price == pytest.approx(110.0, abs=1e-9)
    assert open_rt.exit_time == 2000
    assert open_rt.max_qty == pytest.approx(1.0, abs=1e-9)
    assert open_rt.pnl == pytest.approx(10.0, abs=1e-9)
    assert open_rt.return_pct == pytest.approx(10.0, abs=1e-9)
    assert open_rt.bars == 1


def test_ac1_crossing_zero_closes_one_trip_and_opens_the_opposite() -> None:
    fills = [
        fill(1000, BUY, "1", "100"),
        fill(2000, SELL, "2", "120", commission="0.2"),
        fill(3000, BUY, "1", "110"),
    ]

    closed, open_rt = build_round_trips(fills, TIMES)

    assert open_rt is None
    assert [trip.direction for trip in closed] == ["long", "short"]
    long_trip, short_trip = closed
    assert long_trip.pnl == pytest.approx(19.9, abs=1e-9)
    assert long_trip.fees == pytest.approx(0.1, abs=1e-9)
    assert long_trip.bars == 1
    assert short_trip.entry_time == 2000
    assert short_trip.entry_price == pytest.approx(120.0, abs=1e-9)
    assert short_trip.exit_price == pytest.approx(110.0, abs=1e-9)
    assert short_trip.fees == pytest.approx(0.1, abs=1e-9)
    assert short_trip.pnl == pytest.approx(9.9, abs=1e-9)
    assert short_trip.return_pct == pytest.approx(8.25, abs=1e-9)
    assert short_trip.bars == 1


def test_ac1_no_fills_gives_no_round_trips() -> None:
    assert build_round_trips([], TIMES) == ([], None)


def test_ac1_sorts_fills_by_time() -> None:
    fills = [
        fill(2000, SELL, "1", "110"),
        fill(1000, BUY, "1", "100"),
    ]

    closed, open_rt = build_round_trips(fills, TIMES)

    assert open_rt is None
    assert closed[0].pnl == pytest.approx(10.0, abs=1e-9)


def test_ac1_bars_count_candles_from_entry_up_to_exit() -> None:
    times = [i * HOUR_MS for i in range(10)]
    fills = [fill(2 * HOUR_MS, BUY, "1", "100"), fill(7 * HOUR_MS, SELL, "1", "100")]

    closed, _ = build_round_trips(fills, times)

    assert closed[0].bars == 5


def test_dust_below_one_lot_step_counts_as_flat() -> None:
    """Buy 0.01666 with the fee in BTC, hold 0.01664334, sell 0.01664 (step 0.00001)."""
    from decimal import Decimal

    from papertrading.domain.metrics.round_trips import Assets, build_round_trips
    from papertrading.domain.models import Fill, Side

    buy = Fill(
        1,
        1,
        "BTCUSDT",
        Side.BUY,
        Decimal("60000"),
        Decimal("0.01666"),
        Decimal("999.6"),
        Decimal("0.00001666"),
        "BTC",
        False,
        1_000,
    )
    sell = Fill(
        2,
        2,
        "BTCUSDT",
        Side.SELL,
        Decimal("61000"),
        Decimal("0.01664"),
        Decimal("1015.04"),
        Decimal("1.01504"),
        "USDT",
        False,
        2_000,
    )
    assets = Assets("BTC", "USDT")

    closed, open_rt = build_round_trips([buy, sell], [1_000, 2_000], None, assets, 0.00001)
    assert len(closed) == 1 and open_rt is None

    closed, open_rt = build_round_trips([buy, sell], [1_000, 2_000], None, assets)
    assert closed == [] and open_rt is not None
