"""F21 AC3: Spot DCA on scripted dip-and-recover paths, through the real SDK, engine and matcher.

Setup for the ladder tests: base order 100 USDT, DCA order 90 USDT, price deviation 10%,
deviation multiplier 2, DCA size multiplier 2, 2 DCA orders, fixed take profit 5%.
Zero fees and zero slippage. The base order fills at the open of the candle after it is placed.
"""

from decimal import Decimal

import pytest

from application.f21_support import (
    balances_of,
    bar,
    fills_of,
    open_of,
    run_scripted,
    settings,
)
from papertrading.bots.dca import DCA_CODE, dca_levels, dca_params
from papertrading.bots.numbers import dca_numbers

BASE = {
    "base_order": 100,
    "dca_order": 90,
    "price_deviation": 10,
    "max_dca_orders": 2,
    "deviation_multiplier": 2,
    "dca_size_multiplier": 2,
    "take_profit": 5,
    "cooldown_s": 0,
}
QUOTE = Decimal(1000)


def _params(**extra: object) -> dict[str, object]:
    return dca_params({**BASE, **extra})


def _ladder_candles() -> list:
    return [
        bar(0, 100, 100, 100, 100),
        bar(1, 100, 101, 99, 100),  # the base order fills at this open (100)
        bar(2, 100, 100, 89, 95),  # DCA 1 at 90 fills (89 < 90); take profit re-set
        bar(3, 95, 96, 69, 75),  # DCA 2 at 70 fills (69 < 70); take profit re-set
        bar(4, 80, 85, 79, 85),  # take profit fills (85 > 84.99)
        bar(5, 85, 86, 84, 85),  # the next round's base order fills at 85
    ]


def test_ac3_trigger_prices_and_sizes_with_multipliers_by_hand() -> None:
    # Base fill 100. Cumulative deviations: dev1 = 10 -> 10%; dev2 = 10 * 2 = 20 -> 30%;
    # dev3 = 40 -> 70%. Triggers: 100 * 0.90 = 90; 100 * 0.70 = 70; 100 * 0.30 = 30.
    # Sizes: 90; 90 * 2 = 180; 180 * 2 = 360 quote (the multiplier applies from the second DCA).
    levels = dca_levels(Decimal(100), Decimal(10), Decimal(2), Decimal(90), Decimal(2), 3)
    assert [(float(lv.trigger), float(lv.size)) for lv in levels] == [
        (90.0, 90.0),
        (70.0, 180.0),
        (30.0, 360.0),
    ]


def test_ac3_price_range_drops_the_dca_orders_outside_it() -> None:
    # Lower price 80: the triggers at 70 and 30 are below it, so only the one at 90 is kept.
    levels = dca_levels(
        Decimal(100), Decimal(10), Decimal(2), Decimal(90), Decimal(2), 3, lower=Decimal(80)
    )
    assert [float(lv.trigger) for lv in levels] == [90.0]


async def test_ac3_ladder_average_entry_and_fixed_take_profit_by_hand() -> None:
    # Round 1:
    # - base: 100 / 100 = 1.0 BTC at open 100. Average 100. Take profit 100 * 1.05 = 105.
    # - DCA 1 at 90: 90 / 90 = 1.0 BTC. Cost 190, net 2.0, average 95. Take profit 95 * 1.05 =
    #   99.75 (a multiple of the 0.01 tick).
    # - DCA 2 at 70: 180 / 70 = 2.571428... -> 2.57142 BTC, cost 2.57142 * 70 = 179.9994.
    #   Cost 369.9994, net 4.57142, average 369.9994 / 4.57142 = 80.93752 (rounded).
    #   Take profit 80.93752 * 1.05 = 84.98440, rounded up to the tick: 84.99.
    # - candle 4 high 85 > 84.99: the take profit fills 4.57142 BTC at 84.99. Round 1 ends.
    # Round 2 starts (no cooldown): base 100 / 85 = 1.176470... -> 1.17647 BTC at open 85.
    engine, _ = await run_scripted(DCA_CODE, _params(), _ladder_candles(), settings(QUOTE))
    assert fills_of(engine) == [
        ("BUY", 100.0, 1.0),
        ("BUY", 90.0, 1.0),
        ("BUY", 70.0, 2.57142),
        ("SELL", 84.99, 4.57142),
        ("BUY", 85.0, 1.17647),
    ]
    # USDT: 1000 - 100 (base) - 90 (DCA 1) - 179.9994 (DCA 2) + 4.57142 * 84.99 (388.5249858)
    # - 1.17647 * 85 (99.99995) = 918.5256358.
    assert balances_of(engine)["USDT"] == Decimal("918.5256358")
    numbers = dca_numbers(
        engine.account.fills(),
        "BTC",
        final_equity=Decimal(0),
        initial=Decimal(1000),
        dust=Decimal("0.00001"),
    )
    assert numbers.rounds_completed == 1
    assert numbers.dca_filled == 0
    assert float(numbers.average_entry or 0) == pytest.approx(85.0, abs=1e-3)


async def test_ac3_orders_after_the_base_fill_are_the_dca_ladder_and_the_take_profit() -> None:
    # After candle 1 the open orders are: DCA 1 buy 1.0 at 90, DCA 2 buy 2.57142 at 70, and the
    # take profit sell 1.0 at 105 (average 100 * 1.05).
    engine, _ = await run_scripted(DCA_CODE, _params(), _ladder_candles()[:2], settings(QUOTE))
    assert sorted(open_of(engine)) == [
        ("BUY", 70.0, 2.57142),
        ("BUY", 90.0, 1.0),
        ("SELL", 105.0, 1.0),
    ]


async def test_ac3_trailing_take_profit_sells_after_the_fall_from_the_peak() -> None:
    # Trailing 2%, take profit 5% (target 105 above the average 100). Lower price 95 keeps the DCA
    # orders out, so this round is the base only.
    # Candle 2 high 106 >= 105: armed, peak 106. Low 104 > 106 * 0.98 = 103.88: no exit.
    # Candle 3 high 110: peak 110. Low 106 <= 110 * 0.98 = 107.8: market sell of 1.0 BTC, filled at
    # open 107.5 on candle 4. Round over. Cooldown 3600 s: no new base on candle 4.
    # Candle 5 (one hour after the round end) starts the next base; it fills at candle 6's open
    # 108: 100 / 108 = 0.925925... -> 0.92592 BTC. (If it had started on candle 4 it would fill at
    # candle 5's open 111.)
    candles = [
        bar(0, 100, 100, 100, 100),
        bar(1, 100, 101, 99, 100),
        bar(2, 100, 106, 104, 104),
        bar(3, 104, 110, 106, 109),
        bar(4, 107.5, 108, 107, 108),
        bar(5, 111, 112, 110, 111),
        bar(6, 108, 108, 108, 108),
    ]
    params = _params(take_profit_type="trailing", trailing_pct=2, lower_price=95, cooldown_s=3600)
    engine, _ = await run_scripted(DCA_CODE, params, candles, settings(QUOTE))
    assert fills_of(engine) == [
        ("BUY", 100.0, 1.0),
        ("SELL", 107.5, 1.0),
        ("BUY", 108.0, 0.92592),
    ]


async def test_ac3_stop_loss_ends_the_round_and_stops_the_bot() -> None:
    # Stop loss 15%. Base 1.0 at 100; DCA 1 at 90 fills on candle 2 (low 84), so the average is
    # (100 + 90) / 2.0 = 95 and the stop is 95 * 0.85 = 80.75. Candle 3 low 80 <= 80.75: cancel
    # all (the DCA 2 at 70 and the take profit), and sell the 2.0 BTC at market: it fills at candle
    # 4's open 80, 2.0 * 80 = 160. Then the bot is stopped: a later big rally places nothing.
    # USDT: 1000 - 100 - 90 + 160 = 970.
    candles = [
        bar(0, 100, 100, 100, 100),
        bar(1, 100, 101, 99, 100),
        bar(2, 100, 100, 84, 90),
        bar(3, 90, 91, 80, 85),
        bar(4, 80, 81, 79, 80),
        bar(5, 80, 100, 60, 100),
        bar(6, 100, 150, 99, 150),
    ]
    engine, _ = await run_scripted(DCA_CODE, _params(stop_loss=15), candles, settings(QUOTE))
    assert fills_of(engine) == [("BUY", 100.0, 1.0), ("BUY", 90.0, 1.0), ("SELL", 80.0, 2.0)]
    assert open_of(engine) == []
    assert balances_of(engine)["USDT"] == Decimal(970)


async def test_ac3_lower_price_keeps_the_dca_orders_out() -> None:
    # Lower price 95: the DCA triggers 90 and 70 are below it, so after the base fill only the take
    # profit (105) rests.
    params = _params(lower_price=95)
    engine, _ = await run_scripted(DCA_CODE, params, _ladder_candles()[:2], settings(QUOTE))
    assert open_of(engine) == [("SELL", 105.0, 1.0)]


async def test_ac3_trigger_price_waits_for_the_first_touch() -> None:
    # Trigger 95. Candle 0 range 99..101 does not touch it. Candle 1 range 94..99 does: the base
    # order goes out on candle 1 and fills at candle 2's open 96: 100 / 96 = 1.041666... ->
    # 1.04166 BTC.
    candles = [
        bar(0, 100, 101, 99, 100),
        bar(1, 98, 99, 94, 96),
        bar(2, 96, 97, 95, 96),
    ]
    engine, _ = await run_scripted(DCA_CODE, _params(trigger_price=95), candles, settings(QUOTE))
    assert fills_of(engine) == [("BUY", 96.0, 1.04166)]
