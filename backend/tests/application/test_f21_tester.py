"""F21 tester: hand-checked bot behaviour that the builders' tests do not cover.

Every expected number below is worked out by hand in its comment. Where a comment says "calc",
the value was checked with a plain decimal calculator, not with the code under test.

Matcher rules used (candle_matcher.py): a market order fills at the next candle's open. A resting
limit buy fills when a later low is strictly below its price, a limit sell when a later high is
strictly above it; the fill is at the limit price. An order placed in candle k's callbacks can
first fill in candle k + 1.
"""

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from domain.fixtures import BTCUSDT

from application.f21_live_support import NOW, build_rig, spot_path
from application.f21_support import (
    FEE,
    balances_of,
    bar,
    fills_of,
    open_of,
    run_scripted,
    settings,
)
from application.paper_support import Clock
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.strategies import StrategyService, reject_reserved, validate_name
from papertrading.bots.dca import DCA_CODE, dca_params
from papertrading.bots.grid import GRID_CODE, grid_levels, grid_params, grid_preview
from papertrading.bots.numbers import grid_numbers
from papertrading.bots.params import (
    DCA,
    GRID,
    REBALANCE,
    BotParamsError,
    validate_bot_params,
)
from papertrading.bots.rebalance import (
    PlannedOrder,
    SimSettings,
    hold_value,
    ioc_request,
    is_decision_wake,
    plan_rebalance,
    wake_schedule,
)
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import LotSizeFilter, SymbolInfo
from papertrading.domain.models import Candle, Fill, OrderType, Side, TimeInForce

D = Decimal
HOUR = 3_600_000
FIRST = 600  # the first candle a live run sees (f21_live_support)

# --- Grid ----------------------------------------------------------------------------------------


def test_geometric_levels_and_preview_by_hand() -> None:
    # Lower 100, upper 1600, 4 grids, geometric: ratio 16, so level i = 100 * 16^(i/4) = 100 * 2^i:
    # 100, 200, 400, 800, 1600 (exact, no tick flooring needed).
    raw: dict[str, object] = {
        "investment": 1000,
        "lower_price": 100,
        "upper_price": 1600,
        "grids": 4,
        "mode": "geometric",
    }
    assert grid_levels(D(100), D(1600), 4, "geometric") == [
        D(100),
        D(200),
        D(400),
        D(800),
        D(1600),
    ]
    # Each grid holds 1000 / 4 = 250 quote. Reference price 250 (between 200 and 400):
    # - intervals whose upper level is below 250: k = 0 (100..200). Its base is a limit buy at 100:
    #   floor(250 / 100) = 2.5 BTC.
    # - intervals above the price (k = 1, 2, 3) are bought at market: 3 * 250 = 750 quote, so
    #   base_to_buy = floor(250 / 250) * 3 = 3 BTC.
    # - funds needed = 2.5 * 100 + 3 * 250 = 250 + 750 = 1000 (the whole investment).
    # - profit of one grid: buy 2.5 at 100, sell at 200: gross 2.5 * 100 = 250.
    #   Net: buy fee 0.1% of 2.5 = 0.0025 BTC, valued at 200 = 0.5; received 2.4975 BTC, sell fee
    #   0.1% of 2.4975 * 200 = 0.4995; net = 250 - 0.5 - 0.4995 = 249.0005.
    preview = grid_preview(raw, D(250))
    assert [float(lv) for lv in preview.levels] == [100.0, 200.0, 400.0, 800.0, 1600.0]
    assert preview.quote_per_grid == D(250)
    assert preview.base_to_buy == D(3)
    assert preview.funds_needed == D(1000)
    assert preview.profit_per_grid_gross == D(250)
    assert preview.profit_per_grid_net == D("249.0005")


def test_arithmetic_levels_floor_to_the_tick_by_hand() -> None:
    # 100 to 200 with 3 grids: step 33.333..., levels 100, 133.33 (133.333 floored to the 0.01
    # tick), 166.66 (166.666 floored), 200.
    assert grid_levels(D(100), D(200), 3, "arithmetic", D("0.01")) == [
        D("100.00"),
        D("133.33"),
        D("166.66"),
        D("200.00"),
    ]


def test_grid_numbers_fifo_with_fees_by_hand() -> None:
    # Buy 1 BTC at 100 with a 0.001 BTC fee: 0.999 BTC held, the fee valued at 100 is 0.1 USDT.
    # Sell 0.999 BTC at 110 with a 0.10989 USDT fee (0.1% of 109.89).
    # Pair profit = 0.999 * (110 - 100) - 0.1 (buy fee) - 0.10989 (sell fee) = 9.78011.
    buy = Fill(1, 1, "BTCUSDT", Side.BUY, D(100), D(1), D(100), D("0.001"), "BTC", True, 1)
    sell = Fill(
        2, 2, "BTCUSDT", Side.SELL, D(110), D("0.999"), D("109.89"), D("0.10989"), "USDT", True, 2
    )
    numbers = grid_numbers([buy, sell], "BTC", final_equity=D(0), initial=D(0), started=0, ended=0)
    assert abs(numbers.grid_profit - D("9.78011")) < D("0.000000001")
    assert numbers.matched_trades == 1
    assert numbers.base_held == D(0)


def test_grid_apr_and_runtime_by_hand() -> None:
    # Equity 1100 on 1000 started, after exactly one day: the return is 100 / 1000 = 0.1, and
    # annualised over 365 days it is 0.1 * 365 = 36.5 (as a fraction, so 3650%).
    numbers = grid_numbers(
        [],
        "BTC",
        final_equity=D(1100),
        initial=D(1000),
        started=0,
        ended=86_400_000,
    )
    assert numbers.runtime_ms == 86_400_000
    assert numbers.apr == D("36.5")
    assert numbers.total_pnl == D(100)


GRID_RAW = {
    "investment": 1000,
    "lower_price": 100,
    "upper_price": 1600,
    "grids": 4,
    "mode": "geometric",
}
GRID_SETTINGS = settings(D(1000))


def _grid_params(**extra: object) -> dict[str, object]:
    return grid_params({**GRID_RAW, **extra})


def _zig_candles() -> list:
    """Start at 250 (candle 0 close). The price goes up and down through the levels twice."""
    return [
        bar(0, 250, 250, 250, 250),  # start: market buy of 750 quote, 3 intervals above 250
        bar(1, 250, 255, 245, 250),  # the market buy fills at 250: 3.0 BTC
        bar(2, 250, 420, 250, 400),  # sell 1.0 at 400 fills
        bar(3, 400, 405, 199, 210),  # buy 1.25 at 200 fills (low 199 < 200)
        bar(4, 210, 420, 205, 405),  # sell 1.25 at 400 fills
        bar(5, 405, 405, 195, 200),  # buy 1.25 at 200 fills (low 195 < 200)
        bar(6, 200, 410, 195, 405),  # sell 1.25 at 400 fills; no buy left at 200
        bar(7, 405, 820, 400, 800),  # sell 1.0 at 800 fills; buy at 200 not reached (low 400)
        bar(8, 800, 800, 390, 395),  # buy 0.625 at 400 fills (low 390 < 400)
    ]


async def test_grid_zigzag_through_levels_twice_fills_and_profit_by_hand() -> None:
    # Levels 100, 200, 400, 800, 1600; each grid 250 quote. Zero fees.
    # Start at 250: intervals 1..3 sit above the price, so 750 quote is bought at market: 3.0 BTC
    # at 250 (fill on candle 1). Sells rest at 400, 800, 1600 with 1.0 each. The interval 0 buy
    # rests at 100 for 2.5 BTC.
    # Candle 2 high 420 fills the 400 sell (1.0). Its refill: buy 1.25 at 200 (250 / 200).
    # Candle 3 low 199 fills it; its refill: sell 1.25 at 400.
    # Candle 4 high 420 fills the 400 sell; refill: buy 1.25 at 200.
    # Candle 5 low 195 fills it; refill: sell 1.25 at 400.
    # Candle 6 high 410 fills it; refill: buy 1.25 at 200 (it is not filled in candle 6).
    # Candle 7 high 820 fills the 800 sell (1.0); refill: buy 0.625 at 400 (250 / 400).
    # Candle 8 low 390 fills it; refill: sell 0.625 at 800.
    engine, _ = await run_scripted(GRID_CODE, _grid_params(), _zig_candles(), GRID_SETTINGS)
    assert fills_of(engine) == [
        ("BUY", 250.0, 3.0),
        ("SELL", 400.0, 1.0),
        ("BUY", 200.0, 1.25),
        ("SELL", 400.0, 1.25),
        ("BUY", 200.0, 1.25),
        ("SELL", 400.0, 1.25),
        ("SELL", 800.0, 1.0),
        ("BUY", 400.0, 0.625),
    ]
    # Cash: 1000 - 750 + 400 - 250 + 500 - 250 + 500 + 800 - 250 = 1700 (no fees).
    # Base: 3.0 - 1.0 + 1.25 - 1.25 + 1.25 - 1.25 - 1.0 + 0.625 = 1.625.
    assert bal(engine, "USDT") == D(1700)
    assert bal(engine, "BTC") == D("1.625")
    # Open orders now: buy 2.5 at 100 (never reached), buy 1.25 at 200 (refill from candle 6),
    # sell 0.625 at 800 (refill from candle 8), sell 1.0 at 1600 (never reached).
    assert sorted(open_of(engine)) == [
        ("BUY", 100.0, 2.5),
        ("BUY", 200.0, 1.25),
        ("SELL", 800.0, 0.625),
        ("SELL", 1600.0, 1.0),
    ]
    # FIFO grid profit (sells against the oldest lots):
    # candle 2: 1.0 * (400 - 250) = 150
    # candle 4: 1.25 * (400 - 250) = 187.5 (lot A had 2.0 left)
    # candle 6: 0.75 * (400 - 250) = 112.5 (rest of lot A) + 0.5 * (400 - 200) = 100
    # candle 7: 0.75 * (800 - 200) = 450 (lot B rest) + 0.25 * (800 - 200) = 150 (lot C)
    # Total 1150; matched pieces: 1 + 1 + 2 + 2 = 6; base still held 1.625 (1.0 of lot C and 0.625).
    numbers = grid_numbers(
        engine.account.fills(), "BTC", final_equity=D(0), initial=D(1000), started=0, ended=0
    )
    assert numbers.grid_profit == D(1150)
    assert numbers.matched_trades == 6
    assert numbers.base_held == D("1.625")


async def test_gap_up_through_three_levels_fills_all_and_places_nothing_outside_the_range() -> None:
    # Candle 2 jumps from 250 to 1700 (above the 1600 upper price): sells at 400, 800 and 1600 all
    # fill at their limits. The refills (buys at 200, 400 and 800) are queued, not placed, because
    # the close 1700 is outside the range. Candle 3 also closes outside: still nothing placed.
    candles = [
        bar(0, 250, 250, 250, 250),
        bar(1, 250, 255, 245, 250),
        bar(2, 250, 1700, 250, 1700),
        bar(3, 1700, 1700, 1700, 1700),
    ]
    engine, _ = await run_scripted(GRID_CODE, _grid_params(), candles, GRID_SETTINGS)
    assert sorted(fills_of(engine)) == sorted(
        [("BUY", 250.0, 3.0), ("SELL", 400.0, 1.0), ("SELL", 800.0, 1.0), ("SELL", 1600.0, 1.0)]
    )
    # Cash: 1000 - 750 + 400 + 800 + 1600 = 3050. The resting buy at 100 locks 250 (total stays).
    assert bal(engine, "USDT") == D(3050)
    assert bal(engine, "BTC") == D(0)
    assert open_of(engine) == [("BUY", 100.0, 2.5)]
    # FIFO profit: 1.0 * (400 - 250) + 1.0 * (800 - 250) + 1.0 * (1600 - 250) = 150 + 550 + 1350.
    numbers = grid_numbers(
        engine.account.fills(), "BTC", final_equity=D(0), initial=D(1000), started=0, ended=0
    )
    assert numbers.grid_profit == D(2050)


async def test_price_back_inside_places_the_queued_refills() -> None:
    # The same gap as above, then the close comes back to 300 (inside) on candle 4: the three
    # queued refills are placed. Refill for the sell at 400 is a buy at 200 of 1.25 BTC; the sell
    # at 800 refills a buy at 400 (250 / 400 = 0.625); the sell at 1600 refills a buy at 800
    # (250 / 800 = 0.3125). Placed at candle 4's close, so nothing fills in candle 4.
    candles = [
        bar(0, 250, 250, 250, 250),
        bar(1, 250, 255, 245, 250),
        bar(2, 250, 1700, 250, 1700),
        bar(3, 1700, 1700, 1700, 1700),
        bar(4, 300, 300, 300, 300),
    ]
    engine, _ = await run_scripted(GRID_CODE, _grid_params(), candles, GRID_SETTINGS)
    assert sorted(open_of(engine)) == [
        ("BUY", 100.0, 2.5),
        ("BUY", 200.0, 1.25),
        ("BUY", 400.0, 0.625),
        ("BUY", 800.0, 0.3125),
    ]


async def test_stop_loss_cancels_the_refills_and_sells_all_base_when_asked() -> None:
    # Start at 250, 3.0 BTC bought on candle 1. Candle 2 low 85 fills the buy at 100 (2.5 BTC)
    # and also breaks the stop-loss at 90. The bot cancels its three sells (400, 800, 1600) and
    # the refill it queued for the buy at 100 is never placed. It sells everything it holds:
    # 3.0 + 2.5 = 5.5 BTC at the candle 3 open (240).
    # USDT: 1000 - 750 (market) - 250 (buy at 100) + 5.5 * 240 (1320) = 1320. BTC 0. No open order.
    candles = [
        bar(0, 250, 250, 250, 250),
        bar(1, 250, 255, 245, 250),
        bar(2, 250, 255, 85, 250),
        bar(3, 240, 240, 240, 240),
        bar(4, 240, 240, 240, 240),
    ]
    params = _grid_params(stop_loss=90, sell_base_on_stop=True)
    engine, _ = await run_scripted(GRID_CODE, params, candles, GRID_SETTINGS)
    assert fills_of(engine) == [
        ("BUY", 250.0, 3.0),
        ("BUY", 100.0, 2.5),
        ("SELL", 240.0, 5.5),
    ]
    assert bal(engine, "USDT") == D(1320)
    assert bal(engine, "BTC") == D(0)
    assert open_of(engine) == []


async def test_stop_loss_without_sell_keeps_the_base_and_cancels_the_orders() -> None:
    # Same path, sell_base_on_stop off: the 5.5 BTC stays, the three sells and nothing else rest.
    # USDT: 1000 - 750 - 250 = 0. BTC 5.5.
    candles = [
        bar(0, 250, 250, 250, 250),
        bar(1, 250, 255, 245, 250),
        bar(2, 250, 255, 85, 250),
        bar(3, 240, 240, 240, 240),
    ]
    params = _grid_params(stop_loss=90, sell_base_on_stop=False)
    engine, _ = await run_scripted(GRID_CODE, params, candles, GRID_SETTINGS)
    assert fills_of(engine) == [("BUY", 250.0, 3.0), ("BUY", 100.0, 2.5)]
    assert bal(engine, "USDT") == D(0)
    assert bal(engine, "BTC") == D("5.5")
    assert open_of(engine) == []


# --- DCA -----------------------------------------------------------------------------------------

DCA_QUOTE = settings(D(100000))


def bal(engine: object, asset: str) -> D:
    """Total balance of an asset; an asset the run never held has no entry."""
    return balances_of(engine).get(asset, D(0))  # type: ignore[arg-type]


async def test_dca_multiplier_1_5_size_2_three_dcas_by_hand() -> None:
    # Base order 4000 quote, DCA order 3600 quote, price deviation 10%, deviation multiplier 1.5,
    # size multiplier 2, 3 DCA orders, fixed take profit 5%, cooldown 3600 s. Zero fees.
    # Cumulative deviations: 10; 10 + 15 = 25; 25 + 22.5 = 47.5 (%).
    # Triggers from the base fill at 4000: 3600; 3000; 2100 (4000 * 0.525).
    # Sizes: 3600; 7200; 14400 quote. Quantities (step 0.00001): 1.0; 2.4; 6.85714 (6.857142...).
    # Round 1:
    # - candle 1: base fills 1.0 at 4000 (average 4000, take profit 4200).
    # - candle 2 low 3550: DCA 1 fills 1.0 at 3600 (cost 7600, net 2.0, average 3800, TP 3990).
    # - candle 3 low 2900: DCA 2 fills 2.4 at 3000 (cost 14800, net 4.4, average 3363.636..,
    #   TP 3531.818.. -> 3531.82 rounded up to the tick).
    # - candle 4 low 2050: DCA 3 fills 6.85714 at 2100 (cost 14800 + 14399.994 = 29199.994,
    #   net 11.25714, average 2593.9088 (calc), TP 2723.6042 -> 2723.61 (rounded up)).
    # - candle 5 high 2800 > 2723.61: the take profit sells 11.25714 at 2723.61. Round over.
    # Round 2 (cooldown 3600 s = one hour: the round ended at candle 5, so the base may be placed
    # on candle 6, which fills at candle 7's open):
    # - candle 7 open 2000: base 4000 / 2000 = 2.0 BTC.
    # Orders after candle 7: DCA buys 2.0 at 1800, 4.8 at 1500, 13.71428 at 1050 (14400 / 1050),
    # and the take profit sell 2.0 at 2100.
    candles = [
        bar(0, 4000, 4000, 4000, 4000),
        bar(1, 4000, 4000, 4000, 4000),
        bar(2, 3900, 3900, 3550, 3600),
        bar(3, 3600, 3700, 2900, 2950),
        bar(4, 2950, 2950, 2050, 2100),
        bar(5, 2100, 2800, 2100, 2800),
        bar(6, 2050, 2050, 2050, 2050),
        bar(7, 2000, 2000, 2000, 2000),
    ]
    raw: dict[str, object] = {
        "base_order": 4000,
        "dca_order": 3600,
        "price_deviation": 10,
        "max_dca_orders": 3,
        "deviation_multiplier": 1.5,
        "dca_size_multiplier": 2,
        "take_profit": 5,
        "cooldown_s": 3600,
    }
    engine, _ = await run_scripted(DCA_CODE, dca_params(raw), candles, DCA_QUOTE)
    assert fills_of(engine) == [
        ("BUY", 4000.0, 1.0),
        ("BUY", 3600.0, 1.0),
        ("BUY", 3000.0, 2.4),
        ("BUY", 2100.0, 6.85714),
        ("SELL", 2723.61, 11.25714),
        ("BUY", 2000.0, 2.0),
    ]
    # USDT: 100000 - 29199.994 (round 1 buys) + 11.25714 * 2723.61 (30660.059075, calc)
    # - 4000 (round 2 base) = 97460.065075.
    assert bal(engine, "USDT") == D("97460.0650754")
    assert sorted(open_of(engine)) == [
        ("BUY", 1050.0, 13.71428),
        ("BUY", 1500.0, 4.8),
        ("BUY", 1800.0, 2.0),
        ("SELL", 2100.0, 2.0),
    ]


async def test_dca_trailing_take_profit_exit_price_and_cooldown_then_second_round() -> None:
    # Base 100 quote, trailing take profit 5% (armed at 105) with a 3% trail, lower price 95 keeps
    # the DCA orders out (triggers 90 and 75), cooldown 0.
    # - candle 1 open 100: base fills 1.0 BTC.
    # - candle 2 high 106 >= 105: armed, peak 106; exit line 106 * 0.97 = 102.82; low 103: no exit.
    # - candle 3 high 112: peak 112; exit line 112 * 0.97 = 108.64; low 109: no exit.
    # - candle 4 low 108 <= 108.64: market sell placed; it fills at candle 5's open 107.5.
    # - candle 5 ends the round; with cooldown 0 the next base is placed and fills at candle 6's
    #   open 100: 100 / 100 = 1.0 BTC.
    # USDT: 1000 - 100 + 107.5 - 100 = 907.5. BTC 1.0.
    candles = [
        bar(0, 100, 100, 100, 100),
        bar(1, 100, 101, 99, 100),
        bar(2, 100, 106, 103, 105),
        bar(3, 105, 112, 109, 111),
        bar(4, 111, 111, 108, 108),
        bar(5, 107.5, 108, 107, 108),
        bar(6, 100, 100, 100, 100),
    ]
    raw: dict[str, object] = {
        "base_order": 100,
        "dca_order": 100,
        "price_deviation": 10,
        "max_dca_orders": 2,
        "deviation_multiplier": 1.5,
        "dca_size_multiplier": 2,
        "take_profit": 5,
        "take_profit_type": "trailing",
        "trailing_pct": 3,
        "lower_price": 95,
        "cooldown_s": 0,
    }
    engine, _ = await run_scripted(DCA_CODE, dca_params(raw), candles, settings(D(1000)))
    assert fills_of(engine) == [("BUY", 100.0, 1.0), ("SELL", 107.5, 1.0), ("BUY", 100.0, 1.0)]
    assert bal(engine, "USDT") == D("907.5")
    assert bal(engine, "BTC") == D(1)


async def test_dca_cooldown_blocks_the_next_base_until_it_ends() -> None:
    # Same ladder as above but with a 7200 s cooldown: the round ends at candle 5 (time T + 5 h),
    # so the next base waits until T + 7 h: it is placed on candle 7 and fills at candle 8's open.
    # Candle 7's open must not be bought: the base fills at candle 8's open (2000 -> 2.0 BTC).
    candles = [
        bar(0, 4000, 4000, 4000, 4000),
        bar(1, 4000, 4000, 4000, 4000),
        bar(2, 3900, 3900, 3550, 3600),
        bar(3, 3600, 3700, 2900, 2950),
        bar(4, 2950, 2950, 2050, 2100),
        bar(5, 2100, 2800, 2100, 2800),
        bar(6, 2050, 2050, 2050, 2050),
        bar(7, 1900, 1900, 1900, 1900),
        bar(8, 2000, 2000, 2000, 2000),
    ]
    raw: dict[str, object] = {
        "base_order": 4000,
        "dca_order": 3600,
        "price_deviation": 10,
        "max_dca_orders": 3,
        "deviation_multiplier": 1.5,
        "dca_size_multiplier": 2,
        "take_profit": 5,
        "cooldown_s": 7200,
    }
    engine, _ = await run_scripted(DCA_CODE, dca_params(raw), candles, DCA_QUOTE)
    buys_after_round = [f for f in fills_of(engine) if f[0] == "BUY"][4:]
    assert buys_after_round == [("BUY", 2000.0, 2.0)]


# --- Rebalancing (pure planner) -------------------------------------------------------------------


def _info(symbol: str, base: str, step: str, min_qty: str | None = None) -> SymbolInfo:
    lot = LotSizeFilter(
        min_qty=D(min_qty or step),
        max_qty=D("100000"),
        step_size=D(step),
    )
    return replace(BTCUSDT, symbol=symbol, base_asset=base, quote_asset="USDT", lot_size=lot)


ETH = _info("ETHUSDT", "ETH", "0.00001")
BNB = _info("BNBUSDT", "BNB", "0.001")
INFOS = {"BTCUSDT": BTCUSDT, "ETHUSDT": ETH, "BNBUSDT": BNB}
TARGETS = {"BTCUSDT": D(50), "ETHUSDT": D(30), "BNBUSDT": D(20)}
TAKER = D("0.001")


def _sides(orders: tuple[PlannedOrder, ...]) -> list[tuple[str, Side, Decimal]]:
    return [(o.symbol, o.side, o.quantity) for o in orders]


def test_threshold_exactly_hit_does_not_rebalance_and_just_above_does() -> None:
    # Total value 1000: BTC 5.5 at 100 = 550 (55%, drift +5), ETH 30 at 10 = 300 (30%, drift 0),
    # BNB 37.5 at 4 = 150 (15%, drift -5). No cash.
    # The rule is "drifts beyond the threshold": |drift| > threshold. With threshold 5 the drift
    # of exactly 5 holds. With 4.9 the same drift rebalances.
    holdings = {"BTCUSDT": D("5.5"), "ETHUSDT": D(30), "BNBUSDT": D("37.5")}
    prices = {"BTCUSDT": D(100), "ETHUSDT": D(10), "BNBUSDT": D(4)}
    held = plan_rebalance(TARGETS, holdings, prices, INFOS, D(0), D(5), TAKER)
    assert held.triggered is False
    assert held.orders == ()
    assert held.value == D(1000)
    just = plan_rebalance(TARGETS, holdings, prices, INFOS, D(0), D("4.9"), TAKER)
    assert just.triggered is True


def test_lot_size_floor_leaves_dust_by_hand() -> None:
    # Same portfolio as above, threshold 4 (triggered).
    # Sell: BTC is 50 over target value 500 -> sell 50 / 100 = 0.5 BTC (step 0.00001: exact).
    #   Cash += 0.5 * 100 * (1 - 0.001) = 49.95.
    # Buy: BNB is 50 under 200 -> want 50 / 4 = 12.5 BNB. Cash limit at 1% through the price:
    #   4.04 per BNB, so cash buys 49.95 / 4.04 = 12.3638613... BNB, floored to the 0.001 step:
    #   12.363. Notional 12.363 * 4 = 49.452 (above the 5 minimum).
    #   Left over: 49.95 - 12.363 * 4.04 = 0.00348 quote (dust), and 0.00086 BNB not bought.
    holdings = {"BTCUSDT": D("5.5"), "ETHUSDT": D(30), "BNBUSDT": D("37.5")}
    prices = {"BTCUSDT": D(100), "ETHUSDT": D(10), "BNBUSDT": D(4)}
    plan = plan_rebalance(TARGETS, holdings, prices, INFOS, D(0), D(4), TAKER)
    assert plan.triggered is True
    assert _sides(plan.orders) == [
        ("BTCUSDT", Side.SELL, D("0.5")),
        ("BNBUSDT", Side.BUY, D("12.363")),
    ]


def test_buy_below_the_minimum_notional_is_dropped_and_the_wake_has_no_orders() -> None:
    # BTC 0.46 at 100 = 46 (drift -4), ETH 3 at 10 = 30, BNB 5 at 4 = 20, cash 4. Total 100.
    # Threshold 3 triggers. The BTC buy wants 4 / 100 = 0.04 BTC, but the cash covers only
    # 4 / 101 = 0.0396 at the 1% limit: 0.03960 BTC = 3.96 USDT notional, below the 5 minimum.
    # So no order: the wake is a triggered decision that trades nothing.
    holdings = {"BTCUSDT": D("0.46"), "ETHUSDT": D(3), "BNBUSDT": D(5)}
    prices = {"BTCUSDT": D(100), "ETHUSDT": D(10), "BNBUSDT": D(4)}
    plan = plan_rebalance(TARGETS, holdings, prices, INFOS, D(4), D(3), TAKER)
    assert plan.triggered is True
    assert plan.orders == ()
    assert "nothing tradable" in plan.reason


def test_ioc_request_sits_one_percent_through_the_price() -> None:
    # A buy at 100 is an IOC limit at 101; a sell at 100 is an IOC limit at 99.
    buy = ioc_request(PlannedOrder("BTCUSDT", Side.BUY, D("0.5"), D(100)))
    sell = ioc_request(PlannedOrder("BTCUSDT", Side.SELL, D("0.5"), D(100)))
    assert buy.type is OrderType.LIMIT
    assert buy.time_in_force is TimeInForce.IOC
    assert buy.price == D(101)
    assert sell.price == D(99)


def test_time_intervals_map_to_wake_timeframes_and_counts() -> None:
    # 30m = 15m x 2; 8h = 4h x 2; 12h = 4h x 3; 3d = 1d x 3; 28d = 1d x 28; threshold trigger = 1h.
    assert wake_schedule("time", "30m") == ("15m", 2)
    assert wake_schedule("time", "8h") == ("4h", 2)
    assert wake_schedule("time", "12h") == ("4h", 3)
    assert wake_schedule("time", "3d") == ("1d", 3)
    assert wake_schedule("time", "28d") == ("1d", 28)
    assert wake_schedule("threshold", "1d") == ("1h", 1)
    # With every 3 wakes, wakes 0, 3, 6 decide and 1, 2 do not.
    assert [is_decision_wake(i, 3) for i in range(7)] == [
        True,
        False,
        False,
        True,
        False,
        False,
        True,
    ]


# --- Parameters (AC1 edges) -----------------------------------------------------------------------

COINS_OK = [
    {"coin": "BTC", "allocation": 50},
    {"coin": "ETH", "allocation": 30},
    {"coin": "BNB", "allocation": 20},
]


def _rebalance(**extra: object) -> dict[str, object]:
    return {"investment": 1000, "coins": COINS_OK, **extra}


def _fields(bot: str, raw: Mapping[str, object]) -> list[str]:
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params(bot, raw)
    return [error.field for error in caught.value.errors]


@pytest.mark.parametrize("grids", [1, 151, 0, -5, 2.5])
def test_grid_count_outside_2_to_150_is_a_field_error(grids: object) -> None:
    raw = {"investment": 1000, "lower_price": 100, "upper_price": 200, "grids": grids}
    assert _fields(GRID, raw) == ["grids"]


@pytest.mark.parametrize("grids", [2, 150])
def test_grid_count_at_the_bounds_is_valid(grids: int) -> None:
    raw = {"investment": 1000, "lower_price": 100, "upper_price": 200, "grids": grids}
    assert validate_bot_params(GRID, raw)["grids"] == grids


@pytest.mark.parametrize("deviation", [D("0.09"), D("15.1"), 0, 16])
def test_price_deviation_outside_0_1_to_15_is_a_field_error(deviation: object) -> None:
    raw = {"base_order": 100, "dca_order": 100, "price_deviation": deviation}
    assert _fields(DCA, raw) == ["price_deviation"]


@pytest.mark.parametrize("deviation", [D("0.1"), 15])
def test_price_deviation_at_the_bounds_is_valid(deviation: object) -> None:
    raw = {"base_order": 100, "dca_order": 100, "price_deviation": deviation}
    assert validate_bot_params(DCA, raw)["price_deviation"] == D(str(deviation))


def test_allocations_summing_to_99_is_a_coins_error_with_the_sum_in_the_message() -> None:
    coins = [{"coin": "BTC", "allocation": 60}, {"coin": "ETH", "allocation": 39}]
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params(REBALANCE, _rebalance(coins=coins))
    assert [e.field for e in caught.value.errors] == ["coins"]
    assert "99" in caught.value.errors[0].message


def test_eleven_coins_is_a_coins_error() -> None:
    coins = [{"coin": f"C{i:02d}", "allocation": D(100) / 11} for i in range(11)]
    assert _fields(REBALANCE, _rebalance(coins=coins)) == ["coins"]


def test_one_coin_is_a_coins_error() -> None:
    coins = [{"coin": "BTC", "allocation": 100}]
    assert _fields(REBALANCE, _rebalance(coins=coins)) == ["coins"]


def test_threshold_3_is_a_field_error_on_threshold() -> None:
    assert _fields(REBALANCE, _rebalance(threshold="3")) == ["threshold"]
    assert _fields(REBALANCE, _rebalance(threshold=3)) == ["threshold"]


def test_threshold_from_the_binance_list_is_valid() -> None:
    assert validate_bot_params(REBALANCE, _rebalance(threshold="50"))["threshold"] == "50"


def test_upper_price_below_lower_is_a_field_error_on_upper_price() -> None:
    raw = {"investment": 1000, "lower_price": 200, "upper_price": 100}
    assert _fields(GRID, raw) == ["upper_price"]


def test_every_bad_field_is_reported_together_with_a_hint() -> None:
    raw = {"base_order": 100, "dca_order": 100, "price_deviation": D("15.1"), "max_dca_orders": 0}
    with pytest.raises(BotParamsError) as caught:
        validate_bot_params(DCA, raw)
    fields = [e.field for e in caught.value.errors]
    assert fields == ["price_deviation", "max_dca_orders"]
    assert all(e.hint for e in caught.value.errors)
    assert caught.value.info.location == "price_deviation"


def test_threshold_sent_as_a_json_float_is_accepted() -> None:
    assert validate_bot_params(REBALANCE, _rebalance(threshold=10.0))["threshold"] == "10"


# --- Reserved names -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["bot.grid", "bot.dca", "bot.rebalance", "bot.futures_grid"])
def test_reserved_bot_names_are_rejected(name: str) -> None:
    with pytest.raises(DomainError) as caught:
        reject_reserved(name)
    assert caught.value.info.location == "name"


def test_futures_grid_bot_name_is_a_valid_reference() -> None:
    validate_name("bot.futures_grid")  # the web backtest and start use this name
    with pytest.raises(DomainError):
        validate_name("bot.futures")


async def test_save_strategy_refuses_the_reserved_names_and_keeps_user_names(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "db.sqlite")

    class _NoMarket:
        async def symbol_info(self, symbol: str) -> object:
            return BTCUSDT

    strategies = StrategyService(
        SqliteStrategyStore(db),
        None,  # type: ignore[arg-type]
        _NoMarket(),  # type: ignore[arg-type]
        Clock(NOW),
    )
    for name in ("bot.grid", "bot.dca", "bot.rebalance", "bot.futures_grid"):
        with pytest.raises(DomainError):
            await strategies.save(name, "class X:\n    pass\n")
    # A name that merely starts with "bot" is not reserved; it fails only the name rule for dots.
    with pytest.raises(DomainError):
        await strategies.save("bot.other", "class X:\n    pass\n")


# --- Money (live rig, shared symbol) ------------------------------------------------------


def _closes(path: list[float]) -> dict[int, float]:
    closes = spot_path(path, FIRST)
    closes[FIRST - 1] = 100.0  # the last closed candle when the bots start
    return closes


async def test_a_bot_cannot_start_with_more_than_the_free_spot_balance(tmp_path: Path) -> None:
    rig = build_rig(tmp_path, _closes([100.0]))
    try:
        with pytest.raises(DomainError):
            await rig.bots.start(
                GRID,
                {"investment": 10001, "lower_price": 90, "upper_price": 110, "grids": 2},
                "BTCUSDT",
                "1m",
                D(10001),
            )
        assert rig.spot("USDT") == D(10000)
    finally:
        await rig.close()


async def test_two_grids_on_one_symbol_keep_their_own_orders_and_money(tmp_path: Path) -> None:
    # Two grids on BTCUSDT at 90..110 with 2 grids (levels 90, 100, 110), start price 100:
    # - A: investment 400 (200 per grid). Market buy 200 quote at 100 = 2.0 BTC (one interval is
    #   above the price); limit buy at 90 for floor(200 / 90) = 2.22222 BTC.
    # - B: investment 200 (100 per grid). Market buy 100 quote = 1.0 BTC; limit buy at 90 for
    #   floor(100 / 90) = 1.11111 BTC.
    # Both rest a sell of their bought base at 110 (A 2.0, B 1.0).
    # Candle 600 (close 100): both market buys fill at its open, 100.
    # Candle 602 (low 89, close 89, outside the range): both buys at 90 fill (A 2.22222,
    # B 1.11111). The refill sells at 100 are queued, not placed, while the price is outside.
    # Candle 603 (close 95, inside): the refill sells at 100 are placed.
    # Then B is stopped without selling. A keeps its sells at 100 (2.22222) and 110 (2.0).
    # B spent 100 + 1.11111 * 90 = 199.9999 of its 200, so 0.0001 comes back. Spot USDT:
    # 10000 - 400 (A reserved) - 200 (B reserved) + 0.0001 = 9400.0001.
    rig = build_rig(tmp_path, _closes([100.0, 100.0, 89.0, 95.0]))
    try:
        raw_a = {"investment": 400, "lower_price": 90, "upper_price": 110, "grids": 2}
        raw_b = {"investment": 200, "lower_price": 90, "upper_price": 110, "grids": 2}
        run_a = (await rig.bots.start(GRID, raw_a, "BTCUSDT", "1m", D(400))).record.config.run_id
        run_b = (await rig.bots.start(GRID, raw_b, "BTCUSDT", "1m", D(200))).record.config.run_id
        for index in range(FIRST, FIRST + 4):
            await rig.tick(index)
        await rig.control.stop(run_b, False)
        view_a = await rig.control.view(run_a)
        orders_a = sorted(
            (str(o.side), float(o.price or 0), float(o.orig_qty)) for o in view_a.open_orders
        )
        assert orders_a == [("SELL", 100.0, 2.22222), ("SELL", 110.0, 2.0)]
        assert rig.spot("USDT") == D("9400.0001")
    finally:
        await rig.close()


async def test_dca_stop_loss_ends_the_round_sells_all_and_stops_the_bot() -> None:
    # Base 100 at open 100 (1.0 BTC). DCA 1 at 90 (90 quote, 1.0 BTC) fills on candle 2 (low 89).
    # Cost 190, net 2.0, average 95. Stop-loss 10%: the line is 95 * 0.9 = 85.5.
    # Candle 3 low 80 <= 85.5: the bot cancels its take profit (99.75) and DCA 2 (at 80, not
    # reached) and sells all 2.0 BTC; the sell fills at candle 4's open 82. The bot is stopped,
    # so cooldown 0 does not start a new round on candles 5 and 6.
    # USDT: 1000 - 100 - 90 + 2.0 * 82 = 974. BTC 0. No open order.
    candles = [
        bar(0, 100, 100, 100, 100),
        bar(1, 100, 100, 100, 100),
        bar(2, 100, 100, 89, 95),
        bar(3, 95, 96, 80, 82),
        bar(4, 82, 82, 82, 82),
        bar(5, 82, 82, 82, 82),
        bar(6, 82, 82, 82, 82),
    ]
    raw: dict[str, object] = {
        "base_order": 100,
        "dca_order": 90,
        "price_deviation": 10,
        "max_dca_orders": 2,
        "take_profit": 5,
        "stop_loss": 10,
        "cooldown_s": 0,
    }
    engine, _ = await run_scripted(DCA_CODE, dca_params(raw), candles, settings(D(1000)))
    assert fills_of(engine) == [("BUY", 100.0, 1.0), ("BUY", 90.0, 1.0), ("SELL", 82.0, 2.0)]
    assert bal(engine, "USDT") == D(974)
    assert bal(engine, "BTC") == D(0)
    assert open_of(engine) == []


async def test_dca_trigger_price_waits_for_the_price_then_buys_the_base() -> None:
    # Trigger 95. Candles 0 and 1 close at 100 (no touch of 95): nothing. Candle 2 trades 94 to
    # 100, so the trigger is touched: the base order is placed and fills at candle 3's open 100:
    # 100 / 100 = 1.0 BTC. No other fill.
    candles = [
        bar(0, 100, 100, 100, 100),
        bar(1, 100, 100, 100, 100),
        bar(2, 100, 100, 94, 96),
        bar(3, 100, 100, 100, 100),
    ]
    raw: dict[str, object] = {
        "base_order": 100,
        "dca_order": 90,
        "trigger_price": 95,
        "cooldown_s": 0,
    }
    engine, _ = await run_scripted(DCA_CODE, dca_params(raw), candles, settings(D(1000)))
    assert fills_of(engine) == [("BUY", 100.0, 1.0)]


def _dca_closes(path: list[float]) -> dict[int, float]:
    closes = spot_path(path, FIRST)
    closes[FIRST - 1] = 100.0
    return closes


async def test_a_dca_round_at_stop_returns_its_unspent_reserve_and_cancelled_orders(
    tmp_path: Path,
) -> None:
    # Reserve 1000 from 10000 spot. The base 100 fills at candle 600's open (100): 1.0 BTC.
    # The DCA 1 buy at 90 (90 quote) and the take profit sell stay open; the price stays at 100.
    # Stop without selling: the open buy is cancelled and its lock returns, so the reserve left
    # (1000 - 100 = 900) comes back to spot: 9000 + 900 = 9900 USDT.
    rig = build_rig(tmp_path, _dca_closes([100.0, 100.0]))
    try:
        raw = {
            "base_order": 100,
            "dca_order": 90,
            "price_deviation": 10,
            "max_dca_orders": 1,
            "take_profit": 5,
            "cooldown_s": 0,
        }
        view = await rig.bots.start(DCA, raw, "BTCUSDT", "1m", D(1000))
        run_id = view.record.config.run_id
        assert rig.spot("USDT") == D(9000)
        for index in range(FIRST, FIRST + 2):
            await rig.tick(index)
        await rig.control.stop(run_id, False)
        assert rig.spot("USDT") == D(9900)
        assert rig.is_released(run_id)
    finally:
        await rig.close()


async def test_a_second_bot_cannot_reserve_more_than_what_is_left_of_spot(tmp_path: Path) -> None:
    # Grid A reserves 9000 of the 10000 USDT. Only 1000 is free, so DCA B asking for 1500 is
    # refused and nothing changes: spot 1000 free, A's reserve untouched.
    rig = build_rig(tmp_path, _dca_closes([100.0]))
    try:
        grid_raw = {"investment": 9000, "lower_price": 90, "upper_price": 110, "grids": 2}
        view = await rig.bots.start(GRID, grid_raw, "BTCUSDT", "1m", D(9000))
        run_a = view.record.config.run_id
        assert rig.spot("USDT") == D(1000)
        dca_raw = {
            "base_order": 100,
            "dca_order": 90,
            "price_deviation": 10,
            "max_dca_orders": 1,
            "take_profit": 5,
            "cooldown_s": 0,
        }
        with pytest.raises(DomainError):
            await rig.bots.start(DCA, dca_raw, "BTCUSDT", "1m", D(1500))
        assert rig.spot("USDT") == D(1000)
        assert rig.reserved_left(run_a) == D(9000)
    finally:
        await rig.close()


def test_buy_and_hold_benchmark_is_the_whole_allocation_by_hand() -> None:
    # Investment 1000 USDT, targets 50/30/20, zero fees. At the first close (BTC 20000, ETH 1000,
    # BNB 300) the planner buys: BTC 0.025 (500), ETH 0.3 (300), BNB 0.633 (189.9); cash 10.1.
    # At the last close (BTC 22000, ETH 1100, BNB 330) the hold is worth:
    # 0.025 * 22000 + 0.3 * 1100 + 0.633 * 330 + 10.1 = 550 + 330 + 208.89 + 10.1 = 1098.99.
    # So the benchmark P&L is +98.99, a rebalance is not compared with the first coin alone.
    def c(index: int, close: float) -> Candle:
        return Candle(
            t=HOUR * (1_700_000_000_000 // HOUR + index), o=close, h=close, l=close, c=close, v=1.0
        )

    series = {
        "BTCUSDT": [c(0, 20000), c(1, 22000)],
        "ETHUSDT": [c(0, 1000), c(1, 1100)],
        "BNBUSDT": [c(0, 300), c(1, 330)],
    }
    infos = {"BTCUSDT": BTCUSDT, "ETHUSDT": ETH, "BNBUSDT": BNB}
    sim = SimSettings(
        targets=TARGETS,
        threshold=D(2),
        every=1,
        investment=D(1000),
        quote="USDT",
        fees=FeeSchedule(maker=D(0), taker=D(0)),
    )
    assert hold_value(series, infos, sim) == D("1098.99")


async def test_dca_take_profit_uses_the_average_of_the_net_base_held() -> None:
    # Base 100 quote at open 100 with the default 0.1% fee taken in base: 1.0 BTC bought, 0.999
    # BTC held. Average = 100 / 0.999 = 100.1001001..., take profit 5% = 105.1051051 -> 105.11 (up
    # to the tick). The sell is 0.999 BTC at 105.11, filled by candle 2's high 106.
    # Proceeds 0.999 * 105.11 = 105.00489; fee on the sale in quote 0.1% = 0.10500489.
    # USDT: 1000 - 100 + 105.00489 - 0.10500489 = 1004.89988511. BTC 0. Cooldown 3600 s keeps the
    # next base out of this window.
    candles = [
        bar(0, 100, 100, 100, 100),
        bar(1, 100, 100, 100, 100),
        bar(2, 100, 106, 100, 105),
    ]
    raw: dict[str, object] = {
        "base_order": 100,
        "dca_order": 90,
        "price_deviation": 10,
        "max_dca_orders": 1,
        "take_profit": 5,
        "cooldown_s": 3600,
    }
    engine, _ = await run_scripted(DCA_CODE, dca_params(raw), candles, settings(D(1000), fees=FEE))
    assert fills_of(engine) == [("BUY", 100.0, 1.0), ("SELL", 105.11, 0.999)]
    assert bal(engine, "USDT") == D("1004.89988511")
    assert bal(engine, "BTC") == D(0)
