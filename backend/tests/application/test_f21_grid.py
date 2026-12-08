"""F21 AC2: the Spot Grid on scripted price paths, through the real SDK, engine and matcher.

Setup for most tests: investment 300 USDT, lower 90, upper 110, 2 grids (levels 90, 100, 110),
arithmetic. Each grid gets 300 / 2 = 150 USDT. Zero fees and zero slippage unless a test says so.
Matcher rules (guide): a market order fills at the next candle's open; a limit buy fills when a
later low is strictly below its price, a limit sell when a later high is strictly above it.
"""

from decimal import Decimal

import pytest

from application.f21_support import (
    FEE,
    ZERO_FEES,
    balances_of,
    bar,
    fills_of,
    open_of,
    run_scripted,
    settings,
)
from papertrading.bots.grid import GRID_CODE, grid_levels, grid_params, grid_preview
from papertrading.bots.numbers import grid_numbers
from papertrading.bots.params import BotParamsError, validate_bot_params
from papertrading.domain.models import Fill, Side

BASE = {"investment": 300, "lower_price": 90, "upper_price": 110, "grids": 2}
QUOTE = Decimal(300)


def _params(**extra: object) -> dict[str, object]:
    return grid_params({**BASE, **extra})


def _ladder_candles() -> list:
    """Start at 105; the market buy fills at 105 on candle 1; the 110 sell fills on candle 4."""
    return [
        bar(0, 105, 105, 105, 105),
        bar(1, 105, 106, 104, 105),
        bar(2, 105, 106, 99.5, 100),
        bar(3, 100, 101, 99, 100),
        bar(4, 100, 111, 99, 110),
    ]


async def test_ac2_ladder_at_start_then_sell_refills_one_level_down() -> None:
    # Hand arithmetic:
    # - levels 90, 100, 110; each grid 150 quote.
    # - start at close 105: the interval 100..110 is above the price, so its base is bought at
    #   market with quote 150 (no fee): 150 / 105 = 1.428571 -> 1.42857 BTC (filled at open 105).
    # - the interval 90..100 is below: a limit buy at 90 for floor(150 / 90) = 1.66666 BTC.
    # - the sell on level 110 gets the 1.42857 net: a limit sell at 110.
    # - candle 4 high 111 > 110: the sell fills, refilling a buy one level down at 100 for
    #   qty = floor(150 / 100) = 1.5 BTC.
    # Fills: BUY 105 x 1.42857, SELL 110 x 1.42857.
    # Open: BUY 90 x 1.66666, BUY 100 x 1.5.
    # Balances: the market buy spends 1.42857 * 105 = 149.99985 (its 0.00015 is not spent), the
    # sell brings 1.42857 * 110 = 157.1427: USDT 300 - 149.99985 + 157.1427 = 307.14285;
    # BTC 1.42857 - 1.42857 = 0.
    engine, _ = await run_scripted(GRID_CODE, _params(), _ladder_candles(), settings(QUOTE))
    assert fills_of(engine) == [("BUY", 105.0, 1.42857), ("SELL", 110.0, 1.42857)]
    assert sorted(open_of(engine)) == [("BUY", 90.0, 1.66666), ("BUY", 100.0, 1.5)]
    balances = balances_of(engine)
    assert balances["USDT"] == Decimal("307.14285")
    assert balances.get("BTC", Decimal(0)) == Decimal(0)


async def test_ac2_buy_fill_refills_one_level_up_and_waits_outside_the_range() -> None:
    # Candle 2: low 89 < 90 fills the buy at 90 for 1.66666 BTC. The refill is a sell one level up,
    # at 100 for 1.66666 (no fee). Candle 2 closes at 89, below the lower price 90: nothing new
    # is placed, the refill waits. Candle 3 closes at 95, inside: the waiting sell goes out.
    candles = [
        *_ladder_candles()[:2],
        bar(2, 105, 105, 89, 89),
        bar(3, 89, 95, 88, 95),
    ]
    engine, _ = await run_scripted(GRID_CODE, _params(), candles, settings(QUOTE))
    assert fills_of(engine) == [("BUY", 105.0, 1.42857), ("BUY", 90.0, 1.66666)]
    assert sorted(open_of(engine)) == [("SELL", 100.0, 1.66666), ("SELL", 110.0, 1.42857)]


async def test_ac2_outside_the_range_nothing_is_placed_at_start() -> None:
    # Close 120 is above the upper price 110, so the grid does not start and places nothing.
    engine, _ = await run_scripted(
        GRID_CODE,
        _params(),
        [bar(0, 120, 121, 119, 120), bar(1, 120, 121, 119, 120)],
        settings(QUOTE),
    )
    assert open_of(engine) == []
    assert fills_of(engine) == []


async def test_ac2_trigger_price_starts_the_grid_when_the_range_is_crossed() -> None:
    # Trigger 100. Candle 0 range 104..106 does not contain 100: no start.
    # Candle 1 range 99..104 contains 100: start at close 102.
    # Above 102: interval 100..110 (base bought at market, quote 150 -> fills at open 102:
    # 150 / 102 = 1.470588 -> 1.47058). Below: interval 90..100 is 100 <= 102, limit buy at 90.
    candles = [bar(0, 105, 106, 104, 105), bar(1, 104, 104, 99, 102), bar(2, 102, 103, 101, 102)]
    engine, _ = await run_scripted(GRID_CODE, _params(trigger_price=100), candles, settings(QUOTE))
    assert fills_of(engine) == [("BUY", 102.0, 1.47058)]
    assert sorted(open_of(engine)) == [("BUY", 90.0, 1.66666), ("SELL", 110.0, 1.47058)]


async def test_ac2_take_profit_stops_the_bot_and_cancels_everything() -> None:
    # Take profit 111 (above the upper price 110). Candle 4 high 111: the 110 sell fills first
    # (111 > 110), so its refill is queued; then the take profit hits (111 >= 111) and cancel_all
    # runs, so the queued refill is never placed and the open buy at 90 is cancelled.
    # After candle 4: no open orders, USDT 307.14285 (as above), BTC 0. Candle 5 places nothing.
    candles = [*_ladder_candles(), bar(5, 80, 85, 80, 84)]
    engine, _ = await run_scripted(GRID_CODE, _params(take_profit=111), candles, settings(QUOTE))
    assert fills_of(engine) == [("BUY", 105.0, 1.42857), ("SELL", 110.0, 1.42857)]
    assert open_of(engine) == []
    assert balances_of(engine)["USDT"] == Decimal("307.14285")


async def test_ac2_stop_loss_sells_the_base_when_asked() -> None:
    # Stop loss 85 (below the lower price 90); sell_base_on_stop on.
    # Candle 2 low 84: the buy at 90 fills (84 < 90) for 1.66666 BTC, its refill sell is queued;
    # then the stop hits (84 <= 85): cancel_all cancels the open sell at 110, the queued refill is
    # never placed, and the held base is 1.42857 + 1.66666 = 3.09523 BTC, sold at market at open
    # 100 on candle 3: 3.09523 * 100 = 309.523 USDT.
    # Final USDT: 300 - 149.99985 (start) - 149.9994 (buy at 90) + 309.523 = 309.52375; BTC 0.
    candles = [*_ladder_candles()[:2], bar(2, 105, 105, 84, 96), bar(3, 100, 101, 99, 100)]
    engine, _ = await run_scripted(
        GRID_CODE,
        _params(stop_loss=85, sell_base_on_stop=True),
        candles,
        settings(QUOTE),
    )
    assert fills_of(engine) == [
        ("BUY", 105.0, 1.42857),
        ("BUY", 90.0, 1.66666),
        ("SELL", 100.0, 3.09523),
    ]
    assert open_of(engine) == []
    assert balances_of(engine)["USDT"] == Decimal("309.52375")


async def test_ac2_fees_are_charged_on_the_buy_in_base_and_the_sell_in_quote() -> None:
    # With the default 0.1% fees, the start buy (market, quote 150) fills at 105 for
    # 1.42857 BTC, and the 0.1% fee takes 0.00142857 BTC: 1.42714143 BTC is left, so the
    # sell at 110 is 1.42714 BTC (floored to 1e-5). Its fee is 1.42714 * 110 * 0.001 = 0.1569854
    # USDT. Proceeds 156.9854 - 0.1569854 = 156.8284146 USDT.
    engine, _ = await run_scripted(
        GRID_CODE, _params(), _ladder_candles(), settings(QUOTE, fees=FEE)
    )
    fills = engine.account.fills()
    assert [str(f.side) for f in fills] == ["BUY", "SELL"]
    assert fills[0].commission == Decimal("0.00142857")
    assert fills[0].commission_asset == "BTC"
    assert float(fills[1].qty) == pytest.approx(1.42714)
    assert fills[1].commission == Decimal("0.1569854")
    assert fills[1].commission_asset == "USDT"


def test_ac2_grid_profit_of_one_pair_with_fees_by_hand() -> None:
    # Buy 1.0 BTC at 90 with a 0.001 BTC fee; sell 0.999 BTC at 100 with a 0.0999 USDT fee.
    # Gross: 0.999 * (100 - 90) = 9.99. Fees: buy 0.001 * 90 = 0.09; sell 0.0999.
    # Net profit: 9.99 - 0.09 - 0.0999 = 9.8001. Cash check: 99.9 - 0.0999 - 90 = 9.8001.
    # Ended one day later with 1009.8001 USDT on a 1000 start: APR 0.0098001 * 365 = 3.5770365.
    day_ms = 86_400_000
    fills = [
        Fill(
            1,
            1,
            "BTCUSDT",
            Side.BUY,
            Decimal(90),
            Decimal("1.0"),
            Decimal(90),
            Decimal("0.001"),
            "BTC",
            True,
            1,
        ),
        Fill(
            2,
            2,
            "BTCUSDT",
            Side.SELL,
            Decimal(100),
            Decimal("0.999"),
            Decimal("99.9"),
            Decimal("0.0999"),
            "USDT",
            True,
            2,
        ),
    ]
    numbers = grid_numbers(
        fills,
        "BTC",
        final_equity=Decimal("1009.8001"),
        initial=Decimal(1000),
        started=0,
        ended=day_ms,
    )
    assert numbers.grid_profit == Decimal("9.8001")
    assert numbers.floating_pnl == Decimal(0)
    assert numbers.matched_trades == 1
    assert numbers.base_held == Decimal(0)
    assert float(numbers.apr) == pytest.approx(3.5770365)


def test_ac1_preview_levels_arithmetic_and_geometric_by_hand() -> None:
    # Arithmetic 100..200 with 4 grids: step 25 -> 100, 125, 150, 175, 200.
    arithmetic = grid_levels(Decimal(100), Decimal(200), 4, "arithmetic", Decimal("0.01"))
    assert arithmetic == [Decimal(v) for v in (100, 125, 150, 175, 200)]
    # Geometric 100..400 with 2 grids: ratio 4 per grid pair -> 100, 4^(1/2) = 2 -> 200, 400.
    geometric = grid_levels(Decimal(100), Decimal(400), 2, "geometric", Decimal("0.01"))
    assert geometric == [Decimal(100), Decimal(200), Decimal(400)]


def test_ac1_preview_profit_and_funds_by_hand() -> None:
    # Investment 400, 100..200, 4 grids: 100 quote per grid. Buy level 100 -> 1 BTC.
    # Gross per grid: 1 * (125 - 100) = 25. Buy fee 0.001 BTC valued at 125: 0.125.
    # Received 0.999 BTC; sell fee 0.999 * 125 * 0.001 = 0.124875. Net: 25 - 0.125 - 0.124875
    # = 24.750125.
    # Funds at reference 150: the intervals below 150 (100..125 and 125..150) cost 100 + 100 =
    # 200 quote (1 BTC at 100 and 0.8 BTC at 125 are 100 each). The two intervals above 150
    # (150..175, 175..200) buy 2 * floor(100 / 150) = 2 * 0.66666666 = 1.33333332 BTC, which
    # cost 1.33333332 * 150 = 199.999998. Total 399.999998 quote.
    raw = {"investment": 400, "lower_price": 100, "upper_price": 200, "grids": 4}
    preview = grid_preview(raw, Decimal(150), Decimal("0.00000001"), Decimal("0.01"))
    assert preview.profit_per_grid_gross == Decimal(25)
    assert preview.profit_per_grid_net == Decimal("24.750125")
    assert preview.funds_needed == Decimal("399.999998")


def test_ac1_grid_settings_are_checked_with_field_errors() -> None:
    # 1 grid and 151 grids are outside 2..150. A lower price above the upper price is an error on
    # upper_price. Each is reported with its field name.
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params("grid", {**BASE, "grids": 1})
    assert [e.field for e in caught.value.errors] == ["grids"]
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params("grid", {**BASE, "grids": 151})
    assert [e.field for e in caught.value.errors] == ["grids"]
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params("grid", {**BASE, "lower_price": 120})
    assert [e.field for e in caught.value.errors] == ["upper_price"]


def test_ac1_grid_defaults_are_filled_in() -> None:
    values = validate_bot_params("grid", {"investment": 300, "lower_price": 90, "upper_price": 110})
    assert values["grids"] == 10
    assert values["mode"] == "arithmetic"
    assert values["sell_base_on_stop"] is False
    assert "stop_loss" not in values


async def test_ac2_zero_fee_schedule_charges_no_commission() -> None:
    engine, _ = await run_scripted(
        GRID_CODE, _params(), _ladder_candles(), settings(QUOTE, fees=ZERO_FEES)
    )
    assert all(f.commission == 0 for f in engine.account.fills())
