"""F26 B2: neutral, long and short Futures Grids open and trade as described, on scripted candles
through the real bot source, the futures engine and the candle matcher.

Setup (base_params): investment 1,800, leverage 1, levels 100, 150, 200 (2 grids, arithmetic).
Each level takes 1,800 / 3 = 600 of margin, so 600 of notional at 1x:
- pair 0 (100-150): 600 / 150 = 4 BTC; pair 1 (150-200): 600 / 200 = 3 BTC.
- Start candle at 140 (flat). Matcher: a market order fills at the next open; a limit buy fills
  when a later low is strictly below its price, a limit sell when a later high is strictly above.
Zero fees and slippage.
"""

from decimal import Decimal

import pytest

from application.f26_b2_support import (
    base_params,
    flat,
    futures_fills,
    futures_open,
    net_position,
    path,
    run_futures_bot,
)
from papertrading.bots.futures_grid import futures_grid_preview, initial_position, pair_quantities
from papertrading.bots.params import BotParamsError, validate_bot_params
from papertrading.domain.exchange.fees import FeeSchedule

START = [(140, 140, 140, 140)]


async def test_neutral_starts_flat_and_round_trips_one_grid() -> None:
    # Orders at the start: BUY 4 at 100, SELL 4 at 150 (pair 0), SELL 3 at 200 (pair 1).
    # Low 99 fills the buy at 100. High 151 fills the sell at 150: a grid of 4 x 50 = 200.
    # The buy at 100 is then rested again. Position 0; the 200 sell stays open.
    candles = path([*START, (140, 140, 99, 100), (140, 151, 140, 151), (151, 151, 151, 151)])
    engine, _ = await run_futures_bot(base_params(), candles)
    assert futures_fills(engine) == [("BUY", 100.0, 4.0), ("SELL", 150.0, 4.0)]
    assert futures_open(engine) == [("SELL", 200.0, 3.0, False), ("BUY", 100.0, 4.0, False)]
    assert net_position(engine) == 0.0
    assert engine.rejected == []


async def test_long_covers_the_sells_with_a_market_buy_then_trades_long() -> None:
    # Start at 140: the sells above (150 with 4 BTC, 200 with 3 BTC) need 7 BTC covered, so a
    # market buy of 7 fills at the next open, 140. Then the buy at 100 fills (4 BTC at 100).
    # The sell at 150 is reduce-only: it closes 4 BTC, the first lot (140): 4 x (150 - 140) = 40.
    # Position 7 + 4 - 4 = 7. The 200 sell stays a reduce-only order of 3.
    candles = path(
        [
            *START,
            (140, 140, 140, 140),
            (140, 140, 99, 100),
            (100, 151, 100, 151),
            (151, 151, 151, 151),
        ]
    )
    engine, _ = await run_futures_bot(base_params(direction="long"), candles)
    assert futures_fills(engine) == [
        ("BUY", 140.0, 7.0),
        ("BUY", 100.0, 4.0),
        ("SELL", 150.0, 4.0),
    ]
    assert futures_open(engine) == [("SELL", 200.0, 3.0, True), ("BUY", 100.0, 4.0, False)]
    assert net_position(engine) == 7.0


async def test_short_covers_the_buys_with_a_market_sell_then_trades_short() -> None:
    # Start at 140: the buy at 100 (pair 0) needs 4 BTC covered, so a market sell of 4 fills at
    # 140. High 151 fills the sell at 150 (4 BTC, opening): position -8. Low 99 fills the
    # reduce-only buy at 100 (4 BTC): position -4. Its P&L on the first lot (140):
    # 4 x (140 - 100) = 160.
    # The sell at 150 is rested again (it opens). Position -4.
    candles = path(
        [
            *START,
            (140, 140, 140, 140),
            (140, 151, 140, 151),
            (151, 151, 99, 100),
            (100, 100, 100, 100),
        ]
    )
    engine, _ = await run_futures_bot(base_params(direction="short"), candles)
    assert futures_fills(engine) == [
        ("SELL", 140.0, 4.0),
        ("SELL", 150.0, 4.0),
        ("BUY", 100.0, 4.0),
    ]
    assert futures_open(engine) == [("SELL", 200.0, 3.0, False), ("SELL", 150.0, 4.0, False)]
    assert net_position(engine) == -4.0


async def test_price_outside_the_range_places_nothing() -> None:
    # Start candle at 210 is above the upper price 200: the bot never starts.
    candles = flat([210.0, 210.0, 210.0])
    engine, _ = await run_futures_bot(base_params(), candles)
    assert futures_open(engine) == []
    assert futures_fills(engine) == []


async def test_trigger_price_starts_the_grid_only_when_reached() -> None:
    # Trigger 150: the price 140 is inside the range, but the candles do not reach 150 until
    # the third candle (high 151). Then the grid starts and places its orders for 150 as the close.
    candles = path(
        [(140, 140, 140, 140), (140, 140, 140, 140), (140, 151, 140, 151), (151, 151, 151, 151)]
    )
    engine, _ = await run_futures_bot(base_params(trigger_price=150), candles)
    assert futures_fills(engine) == []
    # Close 151: levels 100 and 150 are at or below it (buys 4 and 3), 200 is above (sell 3).
    assert ("BUY", 100.0, 4.0, False) in futures_open(engine)


def test_pair_quantities_size_each_pair_by_its_upper_price() -> None:
    # Levels 100, 150, 200; a level's share of notional is 600. Pair 0 is sized at 150
    # (600 / 150 = 4) and pair 1 at 200 (600 / 200 = 3), so no pair order exceeds 600 of notional.
    levels = [Decimal("100"), Decimal("150"), Decimal("200")]
    assert pair_quantities(levels, Decimal("600"), Decimal("0.00001")) == [
        Decimal("4"),
        Decimal("3"),
    ]


def test_neutral_has_no_initial_position_long_and_short_do() -> None:
    # At 140: long covers 4 (pair 0, sell at 150) + 3 (pair 1, sell at 200) = 7.
    # Short covers the buy at 100 only, pair 0 = 4.
    quantities = [Decimal("4"), Decimal("3")]
    levels = [Decimal("100"), Decimal("150"), Decimal("200")]
    ref = Decimal("140")
    assert initial_position("neutral", levels, quantities, ref) == 0
    assert initial_position("long", levels, quantities, ref) == 7
    assert initial_position("short", levels, quantities, ref) == -4


def test_preview_numbers_are_hand_values() -> None:
    # 600 notional per level at 1x. The reference 140 lies in pair 0 (100 to 150):
    # gross 4 x (150 - 100) = 200; maker fee 0.1% of (4 x 100 + 4 x 150) = 1.0; net 199.
    # Long at 140 holds 7 BTC, worth 980 of margin at 1x. Neutral holds nothing.
    preview = futures_grid_preview(base_params(), Decimal("140"), Decimal("0.00001"))
    assert preview.levels == [Decimal("100"), Decimal("150"), Decimal("200")]
    assert preview.notional_per_level == Decimal("600")
    assert preview.margin_per_level == Decimal("600")
    assert preview.profit_per_grid_gross == Decimal("200")
    assert preview.profit_per_grid_net == Decimal("199")
    assert preview.initial_position == 0
    long = futures_grid_preview(
        base_params(direction="long"), Decimal("140"), Decimal("0.00001"), fees=FeeSchedule()
    )
    assert long.initial_position == 7
    assert long.initial_margin == Decimal("980")


def test_preview_at_20x_sizes_the_levels_by_leverage() -> None:
    # Leverage 20: a level's notional is 1,800 x 20 / 3 = 12,000, and its margin 600.
    # Pair 0 holds 12,000 / 150 = 80 BTC; pair 1 holds 12,000 / 200 = 60 BTC.
    preview = futures_grid_preview(base_params(leverage=20), Decimal("140"), Decimal("0.00001"))
    assert preview.notional_per_level == Decimal("12000")
    assert preview.margin_per_level == Decimal("600")
    assert preview.leverage == 20


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"grids": 1}, "grids"),
        ({"grids": 170}, "grids"),
        ({"leverage": 0}, "leverage"),
        ({"leverage": 126}, "leverage"),
        ({"direction": "sideways"}, "direction"),
        ({"on_stop": "pause"}, "on_stop"),
        ({"lower_price": 200, "upper_price": 100}, "upper_price"),
        ({"trigger_price": 300}, "trigger_price"),
        ({"upper_stop_price": 200}, "upper_stop_price"),
        ({"lower_stop_price": 100}, "lower_stop_price"),
        ({"investment": 0}, "investment"),
    ],
)
def test_settings_outside_the_rules_are_field_errors(
    changes: dict[str, object], field: str
) -> None:
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params("futures_grid", base_params(**changes))
    assert field in caught.value.info.details


def test_the_grid_count_ranges_from_2_to_169() -> None:
    assert validate_bot_params("futures_grid", base_params(grids=2))["grids"] == 2
    assert validate_bot_params("futures_grid", base_params(grids=169))["grids"] == 169
