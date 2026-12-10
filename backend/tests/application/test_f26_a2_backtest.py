"""F26 A2 in a futures backtest (the engine and its candle matcher, F25 support). Hand numbers.

Fees are 0.1% taker. Prices are flat at 50,000 except where a candle says otherwise. Hour offsets
count from START: the strategy's intents at offset 0 are placed at START and a market order fills
at the open of offset 1.
- Attached TP/SL: buy 0.1 at market. It fills at 50,000 (fee 5). On that fill the take profit (SELL
  52,000) and stop (SELL 48,000) are placed. Offset 3 spikes to a high of 52,100: the take profit
  fires at 52,000, the stop is cancelled. P&L 0.1 x 2,000 = 200; exit fee 0.1% x 5,200 = 5.20.
  Balance 10,000 - 5 + 200 - 5.20 = 10,189.80.
- closePosition: buy 0.1 at market at offset 0 (fills at offset 1). At offset 1 a STOP_MARKET SELL
  closePosition at 48,000 is placed. Offset 3 has a low of 47,000: it fires at 48,000 and sells the
  whole 0.1. P&L -200; fees 5 + 4.80. Balance 10,000 - 5 - 200 - 4.80 = 9,790.20.
- GTD: a limit buy 0.1 @ 48,000 with goodTillDate at offset 5 (plus 999 ms). Offset 6 dips to
  47,500 after the expiry, so it never fills; balance stays 10,000.
- Trailing -2021: a SELL trailing stop with activation 50,000 at a close of 50,000 is crossed (it
  must be above the latest price). It is rejected with -2021 and nothing is placed.
"""

from decimal import Decimal

from application.f25_support import HOUR, START, at, build, market_order, request, series
from papertrading.application.runs import RunStatus

D = Decimal


async def test_attached_take_profit_fires_in_a_backtest_and_cancels_the_stop() -> None:
    plan = {
        0: [
            market_order(
                "BUY",
                "0.1",
                attached_take_profit="52000",
                attached_stop_loss="48000",
            )
        ]
    }
    spike = {3: (50000.0, 52100.0, 50000.0, 52000.0)}
    record = await build(at(plan), trades=series(changes=spike), marks=series()).execute(
        request(leverage=20, margin_mode="ISOLATED")
    )

    assert record.status is RunStatus.DONE
    assert record.futures is not None
    assert record.futures["positions"] == []
    assert abs(float(record.equity_curve[-1].equity) - 10189.80) < 0.01


async def test_close_position_stop_sells_the_whole_leg_at_its_stop_in_a_backtest() -> None:
    plan = {
        0: [market_order("BUY", "0.1")],
        1: [
            {
                "side": "SELL",
                "type": "STOP_MARKET",
                "stop_price": "48000",
                "close_position": True,
            }
        ],
    }
    dip = {3: (50000.0, 50000.0, 47000.0, 47500.0)}
    record = await build(at(plan), trades=series(changes=dip), marks=series()).execute(
        request(leverage=20, margin_mode="ISOLATED")
    )

    assert record.status is RunStatus.DONE
    assert record.futures is not None
    assert record.futures["positions"] == []
    assert abs(float(record.equity_curve[-1].equity) - 9790.20) < 0.01


async def test_good_till_date_expires_a_resting_order_before_it_can_fill() -> None:
    expiry = START + 5 * HOUR + 999  # ms dropped: START + 5 h
    plan = {
        0: [
            {
                "side": "BUY",
                "type": "LIMIT",
                "quantity": "0.1",
                "price": "48000",
                "time_in_force": "GTD",
                "good_till_date": expiry,
            }
        ]
    }
    late_dip = {6: (50000.0, 50000.0, 47500.0, 47500.0)}
    record = await build(at(plan), trades=series(changes=late_dip), marks=series()).execute(
        request(leverage=20, margin_mode="ISOLATED")
    )

    assert record.status is RunStatus.DONE
    assert record.futures is not None
    assert record.futures["positions"] == []
    assert abs(float(record.equity_curve[-1].equity) - 10000.0) < 0.01


async def test_a_trailing_stop_with_a_crossed_activation_is_rejected_with_2021() -> None:
    plan = {
        0: [
            {
                "side": "SELL",
                "type": "STOP_MARKET",
                "quantity": "0.1",
                "stop_price": "50000",
                "trailing_delta": 10,
            }
        ]
    }
    record = await build(at(plan), trades=series(), marks=series()).execute(
        request(leverage=20, margin_mode="ISOLATED")
    )

    assert record.status is RunStatus.DONE
    assert [e.binance_code for e in record.rejected] == [-2021]
    assert record.futures is not None
    assert record.futures["positions"] == []
    assert abs(float(record.equity_curve[-1].equity) - 10000.0) < 0.01
