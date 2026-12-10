"""F26 B2: the futures grid's bot numbers (grid profit, floating P&L, APR, runtime, liquidation
price) and how the futures bot reaches the engine, the live start and the MCP and REST names.

Hand numbers for the long path of test_f26_b2_grid (start 140, quote 10,000, zero fees):
- fills: BUY 7 at 140 (market), BUY 4 at 100, SELL 4 at 150, and the last candle closes at 151.
- grid profit: the SELL of 4 at 150 closes 4 of the first lot (7 at 140): 4 x (150 - 140) = 40.
- position 7 (7 + 4 - 4): the lots left are 3 at 140 and 4 at 100. Their value at 151 is
  3 x (151 - 140) + 4 x (151 - 100) = 33 + 204 = 237 (floating).
- total P&L = 40 + 237 = 277; APR = 277 / 10,000 x 365 x 24 / 3 = 80.884 (runtime 3 hours:
  the candles at 0, 1, 2 and 3 hours from the start).
- matched trades: 1 (one closing leg).
"""

from dataclasses import replace
from decimal import Decimal

import pytest

from application.f26_b2_support import base_params, path, run_futures_bot
from papertrading.application.bots import (
    _backtest_liquidation,
    _futures_request,
    _futures_start,
    describe_bots,
    numbers_dict,
)
from papertrading.application.runs import BacktestRequest, RunRecord
from papertrading.bots.numbers import FuturesGridNumbers, futures_grid_numbers
from papertrading.bots.params import FUTURES_GRID, GRID, RESERVED_NAMES, strategy_params
from papertrading.bots.params import validate_bot_params as validate
from papertrading.domain.models import Fill, Side

HOUR_MS = 3_600_000
LONG_PATH = [
    (140, 140, 140, 140),
    (140, 140, 140, 140),
    (140, 140, 99, 100),
    (100, 151, 100, 151),
]


def _fill(side: Side, price: str, qty: str, commission: str, t: int, trade: int) -> Fill:
    return Fill(
        trade_id=trade,
        order_id=trade,
        symbol="BTCUSDT",
        side=side,
        price=Decimal(price),
        qty=Decimal(qty),
        quote_qty=Decimal(price) * Decimal(qty),
        commission=Decimal(commission),
        commission_asset="USDT",
        is_maker=True,
        time=t,
    )


async def test_long_path_numbers_match_the_hand_values() -> None:
    candles = path(LONG_PATH)
    engine, _ = await run_futures_bot(base_params(direction="long"), candles)
    equity = engine.equity_curve[-1].equity
    assert equity == Decimal("10277")
    numbers = futures_grid_numbers(
        engine.account.fills(),
        final_equity=equity,
        initial=Decimal("10000"),
        started=candles[0].t,
        ended=candles[-1].t,
        liquidation_price=None,
    )
    assert numbers.grid_profit == Decimal("40")
    assert numbers.floating_pnl == Decimal("237")
    assert numbers.total_pnl == Decimal("277")
    assert numbers.position == Decimal("7")
    assert numbers.matched_trades == 1
    assert numbers.runtime_ms == 3 * HOUR_MS
    assert float(numbers.apr) == pytest.approx(80.884, abs=1e-3)
    assert numbers.liquidation_price is None


def test_grid_profit_is_first_in_first_out_with_fees_on_both_legs() -> None:
    # Buy 2 at 100 (fee 0.1 quote), buy 2 at 120 (fee 0.1). Sell 3 at 150 (fee 0.15):
    # lot 1 closes 2: 2 x (150 - 100) = 100, less its fee 0.1 and the sell fee 2/3 of 0.15
    # (0.1), which gives 99.8; lot 2 closes 1: 1 x (150 - 120) = 30, less its fee 0.05 and the
    # sell fee 1/3 of 0.15 (0.05), which gives 29.9. Grid profit 99.8 + 29.9 = 129.7.
    fills = [
        _fill(Side.BUY, "100", "2", "0.1", 1, 1),
        _fill(Side.BUY, "120", "2", "0.1", 2, 2),
        _fill(Side.SELL, "150", "3", "0.15", 3, 3),
    ]
    numbers = futures_grid_numbers(
        fills,
        final_equity=Decimal("0"),
        initial=Decimal("0"),
        started=0,
        ended=0,
        liquidation_price=None,
    )
    assert numbers.grid_profit == Decimal("129.7")
    assert numbers.matched_trades == 2
    assert numbers.position == Decimal("1")


def test_a_short_leg_is_matched_the_other_way_round() -> None:
    # Sell 2 at 150, buy 2 at 120 (no fees): 2 x (150 - 120) = 60; the position is flat.
    fills = [_fill(Side.SELL, "150", "2", "0", 1, 1), _fill(Side.BUY, "120", "2", "0", 2, 2)]
    numbers = futures_grid_numbers(
        fills,
        final_equity=Decimal("1060"),
        initial=Decimal("1000"),
        started=0,
        ended=HOUR_MS,
        liquidation_price=None,
    )
    assert numbers.grid_profit == Decimal("60")
    assert numbers.floating_pnl == Decimal("0")
    assert numbers.position == 0


def test_numbers_dict_carries_the_liquidation_price() -> None:
    numbers = FuturesGridNumbers(
        grid_profit=Decimal("40"),
        floating_pnl=Decimal("237"),
        total_pnl=Decimal("277"),
        apr=Decimal("0.5"),
        runtime_ms=HOUR_MS,
        matched_trades=1,
        position=Decimal("7"),
        liquidation_price=Decimal("95.3815"),
    )
    out = numbers_dict(numbers)
    assert out["grid_profit"] == "40"
    assert out["liquidation_price"] == "95.3815"
    assert out["position"] == "7"
    flat = replace(numbers, liquidation_price=None)
    assert numbers_dict(flat)["liquidation_price"] is None


def test_backtest_liquidation_is_read_from_the_run_futures_positions() -> None:
    request = BacktestRequest(code="", symbol="BTCUSDT", timeframe="1h", start=0, end=1)
    record = RunRecord(run_id="r1", request=request)
    assert _backtest_liquidation(record) is None
    record.futures = {"positions": [{"liquidation_price": Decimal("95.3815")}]}
    assert _backtest_liquidation(record) == Decimal("95.3815")


def test_futures_bots_run_on_the_futures_engine_at_their_leverage() -> None:
    values = validate(FUTURES_GRID, base_params(leverage=20))
    assert _futures_request(FUTURES_GRID, values) == {
        "market": "futures",
        "leverage": 20,
        "stop_on_liquidation": True,
    }
    assert _futures_start(FUTURES_GRID, values) == _futures_request(FUTURES_GRID, values)
    grid_values = validate(GRID, {"investment": 100, "lower_price": 1, "upper_price": 2})
    assert _futures_request(GRID, grid_values) == {}


def test_the_futures_bot_is_listed_with_its_reserved_name_and_settings() -> None:
    summary = {bot.bot: bot for bot in describe_bots()}
    assert FUTURES_GRID in summary
    assert summary[FUTURES_GRID].reserved_name == "bot.futures_grid"
    assert RESERVED_NAMES["bot.futures_grid"] == FUTURES_GRID
    names = [str(row["name"]) for row in summary[FUTURES_GRID].parameters]
    assert names == [
        "direction",
        "investment",
        "leverage",
        "lower_price",
        "upper_price",
        "grids",
        "mode",
        "trigger_price",
        "upper_stop_price",
        "lower_stop_price",
        "on_stop",
    ]


def test_strategy_params_are_the_sandbox_names_with_floats() -> None:
    values = validate(FUTURES_GRID, base_params(lower_stop_price=90))
    out = strategy_params(FUTURES_GRID, values)
    assert out["lower_stop_price"] == 90.0
    assert out["upper_stop_price"] is None
    assert out["direction"] == "neutral"
    assert out["on_stop"] == "keep"
    assert isinstance(out["investment"], float)
