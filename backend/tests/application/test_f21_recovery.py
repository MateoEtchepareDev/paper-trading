"""F21 AC5, restart: a running grid (resting orders and positions) and a running Rebalancing
session survive an app restart with their positions and orders intact, and go on as the run that
never restarted does. The pattern is the F16 and F31 recovery tests: a new process on the same
database, recover(), then the same candles.

The grid is restarted between candle 605 (its BUY at 95 filled; a sell at 100, a buy at 90 and the
sells at 105 and 110 rest) and candle 612. The session is the one of test_f21_rebalance_live."""

from decimal import Decimal
from pathlib import Path

from application.f21_live_support import FIRST, build_rig, closed_at, live_fills, spot_path
from application.f21_rebalance_support import build as build_rebalance
from application.f21_rebalance_support import setup_request
from application.f21_support import ZERO_FEES, balances_of, bar, fills_of, open_of, run_scripted
from application.test_f21_rebalance import PATH as REBALANCE_PATH
from application.test_f21_rebalance_live import FIRST as REBALANCE_FIRST
from application.test_f21_rebalance_live import script as script_rebalance
from papertrading.bots.dca import DCA_CODE, dca_params
from papertrading.bots.params import DCA, GRID
from papertrading.domain.engine.settings import BacktestSettings

D = Decimal
GRID_RAW = {"investment": 400, "lower_price": 90, "upper_price": 110, "grids": 4}
GRID_PATH = [100.0, 100.0, 100.0, 96.0, 94.0, 91.0, 89.0, 92.0, 96.0, 101.0, 106.0, 111.0, 107.0]
SPLIT = FIRST + 5  # candle 605: after the buy at 95 filled and the sell at 100 was queued


def _closes() -> dict[int, float]:
    closes = spot_path(GRID_PATH, FIRST)
    closes[FIRST - 1] = 100.0
    return closes


def _orders(view: object) -> list[tuple[str, float, float]]:
    return sorted(
        (str(o.side), float(o.price or 0), float(o.orig_qty))  # type: ignore[attr-defined]
        for o in view.open_orders  # type: ignore[attr-defined]
    )


async def test_a_running_grid_keeps_its_orders_and_positions_across_a_restart(
    tmp_path: Path,
) -> None:
    uninterrupted = build_rig(tmp_path / "straight", _closes())
    try:
        view = await uninterrupted.bots.start(GRID, GRID_RAW, "BTCUSDT", "1m", D(400))
        run = view.record.config.run_id
        for index in range(FIRST, FIRST + len(GRID_PATH)):
            await uninterrupted.tick(index)
        straight = live_fills(await uninterrupted.control.view(run))
    finally:
        await uninterrupted.close()

    (tmp_path / "restarted").mkdir()
    first = build_rig(tmp_path / "restarted", _closes())
    view = await first.bots.start(GRID, GRID_RAW, "BTCUSDT", "1m", D(400))
    run_id = view.record.config.run_id
    for index in range(FIRST, SPLIT + 1):
        await first.tick(index)
    before = await first.control.view(run_id)
    orders_before, fills_before = _orders(before), live_fills(before)
    spot_before = (first.spot("USDT"), first.spot("BTC"))
    reserved_before = first.reserved_left(run_id)
    assert orders_before and fills_before
    await first.close()

    second = build_rig(tmp_path / "restarted", _closes(), now=closed_at(SPLIT))
    try:
        assert await second.control.recover() == [run_id]
        after = await second.control.view(run_id)
        assert _orders(after) == orders_before
        assert live_fills(after) == fills_before
        assert (second.spot("USDT"), second.spot("BTC")) == spot_before
        assert second.reserved_left(run_id) == reserved_before
        assert not second.is_released(run_id)

        for index in range(SPLIT + 1, FIRST + len(GRID_PATH)):
            await second.tick(index)
        resumed = live_fills(await second.control.view(run_id))
        assert resumed == straight
    finally:
        await second.close()


async def test_a_running_rebalance_session_keeps_its_positions_across_a_restart(
    tmp_path: Path,
) -> None:
    rig = build_rebalance(tmp_path)
    script_rebalance(rig, REBALANCE_PATH)
    view = await rig.agents.start(setup_request(threshold="2"))
    agent_id = view.record.config.agent_id
    for offset in range(3):
        await rig.tick(REBALANCE_FIRST + offset)
    before = rig.agents.live_run(agent_id)
    assert before is not None
    holdings_before = {b.asset: b.total for b in before.wallet.balances()}
    decisions_before = len(rig.store.decisions(agent_id, 50, 0))
    await rig.close()

    again = build_rebalance(tmp_path)
    again.clock.now = rig.clock.now
    try:
        script_rebalance(again, REBALANCE_PATH)
        assert await again.agents.recover() == [agent_id]
        run = again.agents.live_run(agent_id)
        assert run is not None
        assert {b.asset: b.total for b in run.wallet.balances()} == holdings_before
        assert len(again.store.decisions(agent_id, 50, 0)) == decisions_before
        assert (await again.agents.view(agent_id)).record.state.status == "running"
    finally:
        await again.close()


# F21 AC3, restart: a Spot DCA round survives a restart with its average, take profit and resting
# orders. Setup: base order 100 quote, DCA order 630 quote, price deviation 10%, 4 DCA orders, the
# size and deviation multipliers 1, fixed take profit 10%, zero fees. The base fills at 100.
# The triggers are 90, 80, 70 and 60; the DCA buys are 630 / trigger: 7.0, 7.875, 9.0 and 10.5.

DCA_RAW = {
    "base_order": 100,
    "dca_order": 630,
    "price_deviation": 10,
    "max_dca_orders": 4,
    "deviation_multiplier": 1,
    "dca_size_multiplier": 1,
    "take_profit": 10,
    "cooldown_s": 3600,  # no second round starts within the paths
}
DCA_PATH = [100.0, 100.0, 89.0, 79.0, 85.0, 95.0]  # DCA 1 fills at 90, DCA 2 at 80, TP at 94.24
DCA_SPLIT = FIRST + 3  # after DCA 2 filled and the take profit was re-set


def _dca_closes(path: list[float]) -> dict[int, float]:
    closes = spot_path(path, FIRST)
    closes[FIRST - 1] = 100.0
    return closes


async def test_a_dca_round_keeps_its_average_and_take_profit_across_a_restart(
    tmp_path: Path,
) -> None:
    # Hand numbers: the base 1.0 at 100 (cost 100). DCA 1 at 90 buys 7.0 (cost 730, net 8.0).
    # DCA 2 at 80 buys 7.875 (cost 1,360, net 15.875, average 85.66929...). The take profit is
    # 85.66929 * 1.1 = 94.23622, rounded up to the cent: 94.24, for 15.875. DCA 3 (70, 9.0) and
    # DCA 4 (60, 10.5) rest. On 95 the take profit fills 15.875 at 94.24 and the round ends.
    straight_rig = build_rig(tmp_path / "straight", _dca_closes(DCA_PATH))
    try:
        view = await straight_rig.bots.start(DCA, DCA_RAW, "BTCUSDT", "1m", D(3000))
        run = view.record.config.run_id
        for index in range(FIRST, FIRST + len(DCA_PATH)):
            await straight_rig.tick(index)
        straight = live_fills(await straight_rig.control.view(run))
    finally:
        await straight_rig.close()
    assert straight == [
        ("BUY", 100.0, 1.0),
        ("BUY", 90.0, 7.0),
        ("BUY", 80.0, 7.875),
        ("SELL", 94.24, 15.875),
    ]

    (tmp_path / "restarted").mkdir()
    first = build_rig(tmp_path / "restarted", _dca_closes(DCA_PATH))
    view = await first.bots.start(DCA, DCA_RAW, "BTCUSDT", "1m", D(3000))
    run_id = view.record.config.run_id
    for index in range(FIRST, DCA_SPLIT + 1):
        await first.tick(index)
    before = _orders(await first.control.view(run_id))
    assert before == [("BUY", 60.0, 10.5), ("BUY", 70.0, 9.0), ("SELL", 94.24, 15.875)]
    await first.close()

    second = build_rig(tmp_path / "restarted", _dca_closes(DCA_PATH), now=closed_at(DCA_SPLIT))
    try:
        assert await second.control.recover() == [run_id]
        await second.tick(DCA_SPLIT + 1)
        # The recovered round re-sets its take profit at the same price, 94.24.
        assert _orders(await second.control.view(run_id)) == before
        for index in range(DCA_SPLIT + 2, FIRST + len(DCA_PATH)):
            await second.tick(index)
        assert live_fills(await second.control.view(run_id)) == straight
    finally:
        await second.close()


async def test_a_dca_round_with_only_its_take_profit_resting_is_recovered(tmp_path: Path) -> None:
    # Lower price 95: every DCA trigger (90, 80, 70, 60) is below it, so only the base round runs.
    # The base 1.0 fills at 100 and the take profit rests at 110. Restart after that candle: the
    # average is 110 / 1.1 = 100 and the net is the position, 1.0. On 111 the take profit fills.
    # No base order is bought again: the fills are the base and the take profit only.
    raw = {**DCA_RAW, "lower_price": 95}
    path = [100.0, 100.0, 100.0, 111.0]
    split = FIRST + 2
    straight_rig = build_rig(tmp_path / "straight", _dca_closes(path))
    try:
        view = await straight_rig.bots.start(DCA, raw, "BTCUSDT", "1m", D(1000))
        run = view.record.config.run_id
        for index in range(FIRST, FIRST + len(path)):
            await straight_rig.tick(index)
        straight = live_fills(await straight_rig.control.view(run))
    finally:
        await straight_rig.close()
    assert straight == [("BUY", 100.0, 1.0), ("SELL", 110.0, 1.0)]

    (tmp_path / "restarted").mkdir()
    first = build_rig(tmp_path / "restarted", _dca_closes(path))
    view = await first.bots.start(DCA, raw, "BTCUSDT", "1m", D(1000))
    run_id = view.record.config.run_id
    for index in range(FIRST, split + 1):
        await first.tick(index)
    before = _orders(await first.control.view(run_id))
    assert before == [("SELL", 110.0, 1.0)]
    await first.close()

    second = build_rig(tmp_path / "restarted", _dca_closes(path), now=closed_at(split))
    try:
        assert await second.control.recover() == [run_id]
        for index in range(split + 1, FIRST + len(path)):
            await second.tick(index)
        assert live_fills(await second.control.view(run_id)) == straight
    finally:
        await second.close()


async def test_a_dca_round_that_cannot_be_recovered_stops_and_keeps_the_position() -> None:
    # A restart holding 1.0 BTC with no order resting (the trailing round, all DCA filled, so
    # nothing on the venue shows its average). Nothing is bought: the bot stops with the
    # position kept, and the log says so. The later rally places no base order either.
    params = dca_params(
        {**DCA_RAW, "take_profit_type": "trailing", "trailing_pct": 2, "lower_price": 95}
    )
    candles = [bar(i, 100, 100, 100, 100) for i in range(3)]
    candles += [bar(i, 150, 150, 150, 150) for i in range(3, 6)]
    held = BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": D(1000), "BTC": D(1)},
        fees=ZERO_FEES,
        slippage_bps=D(0),
    )
    engine, logs = await run_scripted(DCA_CODE, params, candles, held)
    assert fills_of(engine) == []
    assert open_of(engine) == []
    assert balances_of(engine) == {"USDT": D(1000), "BTC": D(1)}
    assert any("DCA could not recover its round" in line for line in logs)
