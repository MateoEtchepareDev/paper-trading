"""F21 AC2 and AC3, live half: Spot Grid and Spot DCA started through BotService on the paper book,
with the real SDK in-process, on a scripted 1-minute path. The fills of the live run equal the
backtest of the same bot on the same candles (AC6). Funds are reserved from spot and returned on
stop (AC5).

Matcher differences (AC6): both matchers fill a resting limit only when the price trades through
it (strictly), and a placed order is matched against the next candle in the backtest but against
the current book in the live run. The paths here avoid a marketable placement and end with no
order marketable, so the orders and their sizes are the same. The price differs: the candle
matcher fills at the candle's price, the paper book at the limit. The tests check the price is at
the limit or better for the trader, as the candle matcher gives it."""

from decimal import Decimal
from pathlib import Path

from application.f21_live_support import FIRST, build_rig, flat_candles, live_fills, spot_path
from application.f21_support import fills_of, run_scripted, settings
from papertrading.application.bots import live_numbers
from papertrading.bots.dca import DCA_CODE
from papertrading.bots.grid import GRID_CODE
from papertrading.bots.numbers import GridNumbers
from papertrading.bots.params import DCA, GRID
from papertrading.domain.exchange.fees import FeeSchedule

D = Decimal
ZERO = FeeSchedule(maker=D(0), taker=D(0))

GRID_RAW = {"investment": 400, "lower_price": 90, "upper_price": 110, "grids": 4}
GRID_CLOSE_BEFORE = 100.0  # the last closed candle when the run starts
GRID_PATH = [100.0, 100.0, 100.0, 96.0, 94.0, 91.0, 89.0, 92.0, 96.0, 101.0, 106.0, 111.0, 107.0]


def _with_start(path: list[float]) -> dict[int, float]:
    closes = spot_path(path, FIRST)
    closes[FIRST - 1] = GRID_CLOSE_BEFORE
    return closes


async def test_live_grid_fills_equal_the_backtest_on_the_same_path(tmp_path: Path) -> None:
    rig = build_rig(tmp_path, _with_start(GRID_PATH))
    try:
        view = await rig.bots.start(GRID, GRID_RAW, "BTCUSDT", "1m", D(400))
        run_id = view.record.config.run_id
        for index in range(FIRST, FIRST + len(GRID_PATH)):
            await rig.tick(index)
        live = live_fills(await rig.control.view(run_id))

        params = rig.bots.strategy_params_for(GRID, GRID_RAW)
        bars = flat_candles(spot_path(GRID_PATH, FIRST))
        engine, _ = await run_scripted(GRID_CODE, params, bars, settings(D(400), fees=ZERO))
        backtest = fills_of(engine)

        # The ladder by hand: 200 quote at market on 100 (2.0 BTC); rests BUY 100/4 / 95 = 1.05263
        # and BUY 100/4 / 90 = 1.11111; each buy rests a sell one level up for the same quantity.
        assert live == [
            ("BUY", 100.0, 2.0),
            ("BUY", 95.0, 1.05263),
            ("BUY", 90.0, 1.11111),
            ("SELL", 95.0, 1.11111),
            ("SELL", 100.0, 1.05263),
            ("SELL", 105.0, 1.0),
            ("SELL", 110.0, 1.0),
        ]
        assert [(side, qty) for side, _, qty in live] == [(s, q) for s, _, q in backtest]
        for (side, live_price, _), (_, backtest_price, _) in zip(live, backtest, strict=True):
            assert backtest_price <= live_price if side == "BUY" else backtest_price >= live_price
    finally:
        await rig.close()


async def test_live_grid_reserves_from_spot_and_stop_returns_the_funds(tmp_path: Path) -> None:
    rig = build_rig(tmp_path, _with_start(GRID_PATH))
    try:
        view = await rig.bots.start(GRID, GRID_RAW, "BTCUSDT", "1m", D(400))
        run_id = view.record.config.run_id
        assert rig.spot("USDT") == D(9600)
        assert rig.reserved_left(run_id) == D(400)
        for index in range(FIRST, FIRST + len(GRID_PATH)):
            await rig.tick(index)
        result = await rig.control.stop(run_id, True)

        # Buys 200 + 99.99985 + 99.9999 = 399.99975; sells 105.55545 + 105.263 + 105 + 110 =
        # 425.81845. Every base unit is sold (4.16374 in, 4.16374 out), so the grid profit is
        # 25.8187, and the 400 reserved (less what was spent) comes back with it.
        numbers = live_numbers(GRID, result.view, "BTC", D("0.00001"))
        assert isinstance(numbers, GridNumbers)
        assert numbers.grid_profit == D("25.8187")
        assert rig.spot("BTC") == D(0)
        assert rig.spot("USDT") == D("10025.8187")
        assert result.view.record.state.status == "stopped"
        assert rig.is_released(run_id)
    finally:
        await rig.close()


DCA_RAW = {
    "base_order": 100,
    "dca_order": 90,
    "price_deviation": 10,
    "max_dca_orders": 2,
    "deviation_multiplier": 2,
    "dca_size_multiplier": 2,
    "take_profit": 5,
    "cooldown_s": 0,
}
# The ladder of test_f21_dca, on closes: the base fills at 100, DCA 1 at 90 and DCA 2 at 70 fill
# on the dips, the take profit at 84.99 fills on the recovery, and round 2 buys at 85.
DCA_PATH = [100.0, 100.0, 89.0, 69.0, 85.0, 85.0]


async def test_live_dca_fills_equal_the_backtest_on_the_same_path(tmp_path: Path) -> None:
    rig = build_rig(tmp_path, _with_start(DCA_PATH))
    try:
        view = await rig.bots.start(DCA, DCA_RAW, "BTCUSDT", "1m", D(1000))
        run_id = view.record.config.run_id
        for index in range(FIRST, FIRST + len(DCA_PATH)):
            await rig.tick(index)
        live = live_fills(await rig.control.view(run_id))

        params = rig.bots.strategy_params_for(DCA, DCA_RAW)
        bars = flat_candles(spot_path(DCA_PATH, FIRST))
        engine, _ = await run_scripted(DCA_CODE, params, bars, settings(D(1000), fees=ZERO))
        backtest = fills_of(engine)
        # The ladder by hand (test_f21_dca): base 1.0 at 100; DCA 1 at 90 for 1.0; DCA 2 at 70 for
        # 180 / 70 = 2.57142; the take profit at the average 95 * 1.05 is 99.75, then at the
        # average 80.93752 * 1.05 it is 84.99, and the 4.57142 sell fills there. Round 2 buys
        # 1.17647.
        assert live == [
            ("BUY", 100.0, 1.0),
            ("BUY", 90.0, 1.0),
            ("BUY", 70.0, 2.57142),
            ("SELL", 84.99, 4.57142),
            ("BUY", 85.0, 1.17647),
        ]
        assert [(side, qty) for side, _, qty in live] == [(s, q) for s, _, q in backtest]
        for (side, live_price, _), (_, backtest_price, _) in zip(live, backtest, strict=True):
            assert backtest_price <= live_price if side == "BUY" else backtest_price >= live_price
    finally:
        await rig.close()


async def test_live_dca_reserves_from_spot_and_stop_returns_the_funds(tmp_path: Path) -> None:
    rig = build_rig(tmp_path, _with_start(DCA_PATH))
    try:
        view = await rig.bots.start(DCA, DCA_RAW, "BTCUSDT", "1m", D(1000))
        run_id = view.record.config.run_id
        assert rig.spot("USDT") == D(9000)
        assert rig.reserved_left(run_id) == D(1000)
        for index in range(FIRST, FIRST + len(DCA_PATH)):
            await rig.tick(index)
        result = await rig.control.stop(run_id, True)

        # Round 1 spends 100 + 90 + 179.9994 and returns 4.57142 * 84.99 = 388.5249858; round 2
        # spends 1.17647 * 85 = 99.99995 and the stop sells the same 1.17647 at 85 for it back.
        # 1000 - 369.9994 + 388.5249858 = 1018.5255858 is what the run holds; spot had 9000 left.
        assert rig.spot("USDT") == D("10018.5255858")
        assert rig.spot("BTC") == D(0)
        assert rig.is_released(run_id)
        assert result.view.record.state.status == "stopped"
    finally:
        await rig.close()
