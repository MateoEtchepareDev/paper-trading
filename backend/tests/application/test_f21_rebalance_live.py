"""F21 AC4, live part: a Rebalancing session on the fake book with the scripted hourly path.

The same path as test_f21_rebalance.py (index 10 is the first wake; the pure test numbers are
repeated in comments). Zero fees, so the live fills equal the simulator's fills. Differences:
the live IOC fills at the book level (the book sits at each close, so the price is the same), and
the decision times are the clock times of the wakes, not candle opens.
"""

from decimal import Decimal
from pathlib import Path

from application.f21_rebalance_support import BASE, HOUR, NOW, build, setup_request
from application.test_f21_rebalance import INFOS as PURE_INFOS
from application.test_f21_rebalance import PATH, path, settings
from papertrading.application.bots import BotService
from papertrading.bots.rebalance import simulate
from papertrading.domain.agent.session import Status
from papertrading.domain.models import OrderType, Side, TimeInForce

D = Decimal
FIRST = 10  # the first wake: candle 10 (candle 9 is the last closed candle at start)
PRE = ("20000", "1000", "300")  # candle 9, seen at start


def script(rig, closes: list[tuple[str, str, str]]) -> None:
    rig.candles.script(FIRST - 1, *PRE)
    for offset, closed in enumerate(closes):
        rig.candles.script(FIRST + offset, *closed)


async def run_path(tmp_path: Path, closes, **setup):  # type: ignore[no-untyped-def]
    rig = build(tmp_path)
    script(rig, closes)
    view = await rig.agents.start(setup_request(**setup))
    agent_id = view.record.config.agent_id
    for offset in range(len(closes)):
        await rig.tick(FIRST + offset)
    return rig, agent_id


def fills_of(rig, agent_id: str) -> list[tuple[str, Side, Decimal, Decimal]]:  # type: ignore[no-untyped-def]
    run = rig.agents.live_run(agent_id)
    assert run is not None
    return [(f.symbol, f.side, f.qty, f.price) for f in run.account.fills()]


async def test_threshold_session_trades_like_the_backtest(tmp_path: Path) -> None:
    rig, agent_id = await run_path(tmp_path, PATH, threshold="2")
    try:
        live = fills_of(rig, agent_id)
        sim = simulate(path(PATH), PURE_INFOS, settings())
        assert live == [(f.symbol, f.side, f.qty, f.price) for f in sim.fills]
        assert len(live) == 6
        run = rig.agents.live_run(agent_id)
        assert run is not None
        assert run.equity() == D("1150.18")  # the same as the backtest, zero fees
    finally:
        await rig.close()


async def test_the_decisions_carry_the_reason_of_each_wake(tmp_path: Path) -> None:
    rig, agent_id = await run_path(tmp_path, PATH, threshold="2")
    try:
        decisions = sorted(rig.store.decisions(agent_id, 20, 0), key=lambda d: d.time)
        wakes = [d for d in decisions if d.trigger == "wake"]
        assert [d.action for d in wakes] == ["adjust", "adjust", "hold", "hold"]
        assert "initial allocation; 3 of 3 IOC orders placed" in wakes[0].reasoning
        # BTC 550 of 1,050 = 52.4% against 50%: drift 2.4 > 2; the three IOC orders all fill.
        assert wakes[1].reasoning == (
            "BTCUSDT 52.4% vs target 50% > 2% threshold; 3 of 3 IOC orders placed"
        )
        assert "no drift above the 2% threshold" in wakes[2].reasoning
        # Own fills woke the session as well: those rows are holds that wait for the next candle.
        assert all(d.action == "hold" for d in decisions if d.trigger != "wake")
    finally:
        await rig.close()


async def test_orders_are_ioc_limits_at_the_market_on_the_book(tmp_path: Path) -> None:
    rig, agent_id = await run_path(tmp_path, PATH[:1], threshold="2")
    try:
        run = rig.agents.live_run(agent_id)
        assert run is not None
        orders = run.account.history()
        assert len(orders) == 3
        for order in orders:
            assert order.type is OrderType.LIMIT
            assert order.time_in_force is TimeInForce.IOC
        btc = next(o for o in orders if o.symbol == "BTCUSDT")
        # 20,000 * 1.01 = 20,200 limit; the book sits at 20,000, so the fill is 20,000.
        assert btc.price == D(20200)
        assert btc.orig_qty == D("0.025")
    finally:
        await rig.close()


PLUNGE = [
    ("20000", "1000", "300"),  # candle 10: initial allocation
    ("20000", "1000", "300"),  # candle 11: flat
    ("20000", "1000", "300"),  # candle 12: flat
    ("20000", "1000", "300"),  # candle 13: flat
    ("15000", "1000", "300"),  # candle 14: BTC falls to 15,000; equity 875 is below 950 (5% stop)
]


async def test_stop_loss_with_sell_all_sells_everything_to_spot(tmp_path: Path) -> None:
    # Threshold 50 keeps the plunge from trading. After the initial buys the 5% stop closes the
    # session (the 20% total loss limit is not reached): BTC 0.025 * 15,000 = 375, ETH 0.3 * 1,000
    # = 300, BNB 0.633 * 300 = 189.9, cash 10.1. Total 875. Sell all: every coin is sold at the
    # book, so spot USDT is 875 and no coin is left.
    rig, agent_id = await run_path(tmp_path, PLUNGE, threshold="50", stop_loss="5", sell_all=True)
    try:
        run = rig.agents.live_run(agent_id)
        assert run is None or run.state.status == Status.STOPPED
        assert rig.spot("BTC") == 0
        assert rig.spot("ETH") == 0
        assert rig.spot("BNB") == 0
        assert rig.spot("USDT") == D(875)
    finally:
        await rig.close()


async def test_stop_loss_without_sell_all_returns_the_coins_to_spot(tmp_path: Path) -> None:
    # The same stop with sell all off: the coins go back to spot as they are, cash too.
    rig, agent_id = await run_path(tmp_path, PLUNGE, threshold="50", stop_loss="5", sell_all=False)
    try:
        record = rig.store.load(agent_id)
        assert record is not None
        assert record.state.stop_reason == "risk_stop:stop_loss"
        assert rig.spot("BTC") == D("0.025")
        assert rig.spot("ETH") == D("0.3")
        assert rig.spot("BNB") == D("0.633")
        assert rig.spot("USDT") == D("10.1")
    finally:
        await rig.close()


def bot_service(rig) -> BotService:  # type: ignore[no-untyped-def]
    return BotService(None, None, None, None, rig.agents)  # type: ignore[arg-type]


async def test_live_numbers_with_no_trades_match_hand_arithmetic(tmp_path: Path) -> None:
    # Threshold 50 keeps the plunge from trading. The initial buys are 0.025 BTC, 0.3 ETH, 0.633 BNB
    # and 10.1 USDT cash. At 15,000/1,000/300 the equity is 375 + 300 + 189.9 + 10.1 = 875, and the
    # buy and hold of the same allocation is also 875, so the P&L against it is zero.
    rig, agent_id = await run_path(tmp_path, PLUNGE, threshold="50")
    try:
        record = rig.store.load(agent_id)
        assert record is not None and record.config.rebalance is not None
        starts = {s: D(p) for s, p in record.config.rebalance["start_prices"].items()}
        assert starts == {"BTCUSDT": D(20000), "ETHUSDT": D(1000), "BNBUSDT": D(300)}
        numbers = await bot_service(rig).rebalance_numbers(await rig.agents.view(agent_id))
        assert numbers["equity"] == "875"
        assert numbers["pnl"] == "-125"
        assert numbers["hold_value"] == "875"
        assert numbers["pnl_vs_hold"] == "0"
        assert numbers["rebalances"] == 0
        assert numbers["targets"] == {"BTC": "50", "ETH": "30", "BNB": "20"}
        # Shares of the equity: BTC 375 / 875 = 42.857%, ETH 300 / 875 = 34.286%, BNB 189.9 / 875.
        current = {c: float(D(v)) for c, v in numbers["current"].items()}
        assert abs(current["BTC"] - 42.857) < 0.001
        assert abs(current["ETH"] - 34.286) < 0.001
        assert abs(current["BNB"] - 21.703) < 0.001
    finally:
        await rig.close()


async def test_live_numbers_against_buy_and_hold_after_a_rebalance(tmp_path: Path) -> None:
    # One rebalance at 22,000 (BTC 52.4% against 50% + 2%). The hold keeps the initial allocation:
    # 10.1 + 0.025 * 24,000 + 0.3 * 1,100 + 0.633 * 330 = 1,148.99 at the last close. The equity is
    # 1,150.18, so the session is 1.19 ahead of holding. Two decisions placed orders: the initial
    # allocation and the rebalance, so one rebalance.
    rig, agent_id = await run_path(tmp_path, PATH, threshold="2")
    try:
        numbers = await bot_service(rig).rebalance_numbers(await rig.agents.view(agent_id))
        assert numbers["equity"] == "1150.18"
        assert numbers["hold_value"] == "1148.99"
        assert numbers["pnl_vs_hold"] == "1.19"
        assert numbers["rebalances"] == 1
    finally:
        await rig.close()


def test_candle_close_times_match_the_scripted_hours() -> None:
    assert BASE + 10 * HOUR < NOW < BASE + 11 * HOUR
