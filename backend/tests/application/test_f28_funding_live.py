"""F28 phase B: the funding arbitrage bot live, on fake legs (the spot sub-wallet and the futures
owner) that charge the same fees as the bot numbers, with a real SQLite store. Hand numbers:
investment 1,000 USDT, 10% buffer, so 900 deployed; price 50,000 gives 0.018 BTC; spot fee 0.1%,
futures fee 0.05%; leverage 2, so the short's margin is 0.018 x 50,000 / 2 = 450."""

from typing import Any

import pytest

from application.f28_live_support import (
    OWNER_ID,
    SETTINGS,
    SYMBOL,
    Clock,
    D,
    FakeShort,
    FakeSpot,
    build,
    numbers_of,
)
from papertrading.adapters.outbound.storage.database import Database
from papertrading.bots.funding_arb import Step, simulate_hedge
from papertrading.domain.errors import DomainError


async def test_start_opens_both_legs_with_the_exact_reserved_amounts(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    status = await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert status["status"] == "open"
    # 1,000 reserved from spot: the buffer of 100 stays in the sub-wallet, 900 buys 0.018 BTC.
    assert spot.main == D(4000)
    assert spot.sub[OWNER_ID] == {"USDT": D(100) - D("0.9"), "BTC": D("0.018")}
    # The short is the same 0.018 BTC, its margin 0.018 x 50,000 / 2 = 450 from the futures wallet.
    assert short.short[OWNER_ID] == D("0.018")
    assert short.margin[OWNER_ID] == D(450)
    assert short.free == D("10000") - D(450) - D("0.45")
    assert status["spot_notional"] == "900.000"
    assert status["futures_notional"] == "900.000"
    assert status["liquidation_price"] is not None


async def test_two_funding_periods_are_collected_by_the_short(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    # 0.018 BTC x 50,000 x 0.01% = 0.09 per period, so two periods give 0.18.
    short.charge(OWNER_ID, D("0.0001"))
    short.charge(OWNER_ID, D("0.0001"))
    status = await bot.status(OWNER_ID)
    assert status is not None
    assert status["funding_periods"] == 2
    assert D(status["funding_collected"]) == D("0.18")


async def test_stop_closes_both_legs_and_releases_to_the_cent(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    status = await bot.stop(OWNER_ID)
    assert status["status"] == "stopped"
    assert not short.has_position(OWNER_ID, SYMBOL)
    assert OWNER_ID not in spot.sub
    # Spot: 5,000 - 1,000 reserved, the 900 sale less its 0.9 fee, and the 0.9 buy fee.
    # 4,000 + 100 - 0.9 + 900 - 0.9 = 4,998.20.
    assert spot.main == D("4998.20")
    # Futures: 10,000 - 450 margin - 0.45 open fee - 0.45 close fee, margin released = 9,999.10.
    assert short.free == D("9999.10")
    numbers = numbers_of(status)
    assert numbers["fees"] == D("2.70")
    assert numbers["net"] == D("-2.70")


async def test_a_liquidation_closes_the_spot_leg_and_stops_the_bot(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    funding = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    await funding.start()
    await funding.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    short.liquidate(OWNER_ID)
    short.emit(D(60000))
    await funding.close()
    status = await funding.status(OWNER_ID)
    assert status is not None
    assert status["status"] == "liquidated"
    assert OWNER_ID not in spot.sub
    assert spot.main == D("4998.20")
    # The short is taken at the liquidation price, 50,000 x (1 + 0.995 / 2) = 74,875, so its
    # loss is (50,000 - 74,875) x 0.018 = -447.75; the fees are the two entries and the spot exit.
    numbers = numbers_of(status)
    assert numbers["basis_pnl"] == D("-447.75")
    assert numbers["fees"] == D("2.25")


async def test_a_restart_recovers_both_legs_and_the_funding_count(tmp_path: Any) -> None:
    clock = Clock()
    db_path = tmp_path / "db.sqlite"
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    before = build(Database(db_path), spot, short, clock)
    await before.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    short.charge(OWNER_ID, D("0.0001"))
    short.charge(OWNER_ID, D("0.0001"))
    # A new process: a new service on the same database, the same exchange state.
    after = build(Database(db_path), spot, short, clock)
    restored = await after.start()
    assert restored == [OWNER_ID]
    status = await after.status(OWNER_ID)
    assert status is not None
    assert status["status"] == "open"
    assert status["funding_periods"] == 2
    assert D(status["funding_collected"]) == D("0.18")
    assert spot.sub[OWNER_ID] == {"USDT": D("99.1"), "BTC": D("0.018")}
    stopped = await after.stop(OWNER_ID)
    assert stopped["status"] == "stopped"
    assert spot.main == D("4998.20")  # the recovered sub-wallet goes back to spot


async def test_a_refused_short_sells_the_spot_leg_and_stops_the_bot(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    short.refuse_open = True
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    with pytest.raises(DomainError):
        await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    status = await bot.status(OWNER_ID)
    assert status is not None
    assert status["status"] == "stopped"
    assert status["reason"] == "short refused: insufficient_balance"
    assert not short.has_position(OWNER_ID, SYMBOL)
    assert spot.main == D("4998.20")


async def test_a_refused_spot_buy_leaves_nothing_open(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    spot.refuse_buy = True
    short = FakeShort(D(10000), D(50000))
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    with pytest.raises(DomainError):
        await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert spot.main == D(5000)
    assert short.margin == {}


async def test_the_entry_waits_for_the_spread_and_the_tick_opens_it(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D("49900"))  # -0.2% against the -0.1% target: waits
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    status = await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert status["status"] == "waiting"
    assert not short.has_position(OWNER_ID, SYMBOL)
    short.mark_px = D("49960")  # -0.08%: opens
    await bot.tick()
    assert (await bot.status(OWNER_ID) or {})["status"] == "open"


async def test_a_reverse_carry_rate_is_refused_and_nothing_is_reserved(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock, rate=D("-0.0001"))
    with pytest.raises(DomainError) as caught:
        await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert caught.value.info.location == "direction"
    assert spot.main == D(5000)


async def test_keep_leaves_both_legs_open_and_the_funds_reserved(tmp_path: Any) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    status = await bot.stop(OWNER_ID, close=False)
    assert status["status"] == "kept"
    assert short.has_position(OWNER_ID, SYMBOL)
    assert spot.main == D(4000)


async def test_backtest_and_live_agree_on_the_same_scripted_prices(tmp_path: Any) -> None:
    # Three steps: open at 50,000; then spot 50,100 and mark 50,200 with a 0.01% period; then spot
    # 49,900, mark 49,950 with a 0.02% period, and the stop. The simulator runs the same steps.
    steps = [
        Step(spot=D(50000), mark=D(50000)),
        Step(spot=D(50100), mark=D(50200), funding_rate=D("0.0001")),
        Step(spot=D(49900), mark=D(49950), funding_rate=D("0.0002")),
    ]
    sim = simulate_hedge(
        steps,
        [D("0.0001")] * 9,
        D(1000),
        SETTINGS,
        lot_step=D("0.001"),
        stop_at=2,
    )
    assert sim.numbers is not None
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    bot = build(Database(tmp_path / "db.sqlite"), spot, short, clock)
    status = await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert status["status"] == "open"
    spot.px = D(50100)
    short.emit(D(50200))
    short.charge(OWNER_ID, D("0.0001"))
    spot.px = D(49900)
    short.emit(D(49950))
    short.charge(OWNER_ID, D("0.0002"))
    live = numbers_of(await bot.stop(OWNER_ID))
    assert live["funding_collected"] == sim.numbers.funding_collected
    assert live["basis_pnl"] == sim.numbers.basis_pnl
    assert live["fees"] == sim.numbers.fees
    assert live["net"] == sim.numbers.net
