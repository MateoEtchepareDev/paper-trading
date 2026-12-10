"""F26 B2: the stop prices end the bot, and a liquidation stops it.

Setup as in test_f26_b2_grid: investment 1,800, levels 100, 150, 200, 2 grids, start at 140.

Stop prices (a stop cancels the open orders and the answers the fills queued; with on_stop
"close" it closes the position with a reduce-only market order at the next open):
- keep, lower stop 90: the buy at 100 fills on the candle with low 85, and the same candle hits
  the stop. Fills: the buy of 4 at 100. Open orders: none. Position: 4 (kept).
- close, lower stop 90: the same, plus a reduce-only sell of 4 at the next open, 88.
  Position 0.
- take profit as the upper stop of a long grid (stop 205): the long covers 7 BTC at 140. The buy
  at 100 (4) fills; the candle with high 206 fills the sells at 150 (4) and 200 (3) and hits the
  stop. Position 7 + 4 - 4 - 3 = 4 (kept), and no order is left.

Liquidation (leverage 20: a level is 1,800 x 20 / 3 = 12,000 of notional, so pair 0 holds 80 BTC):
- The buy of 80 at 100 fills at the candle with low 99. Its isolated margin is 12,000 / 20 =
  400 (a position's wallet is its margin). Liquidation price of one long leg (MMR 0.4%, cum 0):
  LP = (400 - 80 x 100) / (80 x (0.004 - 1)) = -7,600 / -79.68 = 95.3815.
- The candle with low 95 is below LP, so the position is liquidated at LP. The bot stops: the
  run is cut at that candle, its open orders are cancelled, and no order follows.
- Control: the same path with low 96 is above LP, so nothing is liquidated and the bot runs on.
"""

import pytest

from application.f26_b2_support import (
    base_params,
    futures_fills,
    futures_open,
    net_position,
    path,
    run_futures_bot,
)

START = [(140, 140, 140, 140)]
LOW_TOUCH = (140, 140, 85, 88)  # low 85: the buy at 100 fills and the stop at 90 is hit


async def test_keep_stop_ends_the_bot_and_keeps_the_position() -> None:
    candles = path([*START, LOW_TOUCH])
    engine, _ = await run_futures_bot(base_params(lower_stop_price=90), candles)
    assert futures_fills(engine) == [("BUY", 100.0, 4.0)]
    assert futures_open(engine) == []
    assert net_position(engine) == 4.0


async def test_close_stop_closes_the_position_at_the_next_open() -> None:
    candles = path([*START, LOW_TOUCH, (88, 88, 88, 88)])
    engine, _ = await run_futures_bot(base_params(lower_stop_price=90, on_stop="close"), candles)
    assert futures_fills(engine) == [("BUY", 100.0, 4.0), ("SELL", 88.0, 4.0)]
    assert futures_open(engine) == []
    assert net_position(engine) == 0.0


async def test_take_profit_as_the_upper_stop_of_a_long_grid_ends_it() -> None:
    candles = path(
        [
            *START,
            (140, 140, 140, 140),
            (140, 140, 99, 100),
            (100, 206, 100, 206),
            (206, 206, 206, 206),
        ]
    )
    engine, _ = await run_futures_bot(base_params(direction="long", upper_stop_price=205), candles)
    assert futures_fills(engine) == [
        ("BUY", 140.0, 7.0),
        ("BUY", 100.0, 4.0),
        ("SELL", 150.0, 4.0),
        ("SELL", 200.0, 3.0),
    ]
    assert futures_open(engine) == []
    assert net_position(engine) == 4.0


async def test_liquidation_stops_the_bot_at_its_candle() -> None:
    candles = path([*START, (140, 140, 99, 100), (100, 100, 95, 96), (96, 150, 96, 150)])
    engine, _ = await run_futures_bot(base_params(leverage=20), candles)
    account = engine.futures_account
    assert account is not None
    [event] = account.liquidations
    assert float(event.price) == pytest.approx(95.3815, abs=1e-4)
    assert futures_fills(engine) == [("BUY", 100.0, 80.0)]
    assert futures_open(engine) == []
    assert net_position(engine) == 0.0


async def test_a_mark_above_the_liquidation_price_liquidates_nothing() -> None:
    candles = path([*START, (140, 140, 99, 100), (100, 100, 96, 96)])
    engine, _ = await run_futures_bot(base_params(leverage=20), candles)
    assert engine.futures_account is not None
    assert engine.futures_account.liquidations == []
    assert net_position(engine) == 80.0
    assert ("SELL", 150.0, 80.0, False) in futures_open(engine)


async def test_a_liquidation_with_on_stop_close_sends_no_order() -> None:
    # Liquidated at 95.3815: the bot stops by the liquidation, not by a stop price, so it sends
    # no reduce-only sell. The position is already gone.
    candles = path([*START, (140, 140, 99, 100), (100, 100, 95, 96)])
    engine, _ = await run_futures_bot(base_params(leverage=20, on_stop="close"), candles)
    assert futures_fills(engine) == [("BUY", 100.0, 80.0)]
    assert net_position(engine) == 0.0
