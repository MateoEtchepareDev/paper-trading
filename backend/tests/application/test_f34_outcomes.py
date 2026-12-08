"""F34 decision outcomes on a hand-built session (AC1), nulls until due and for missing candles
(AC2). Candle closes and fills are written out; each expected number is worked out by hand next
to its assertion.

Candle i opens at BASE + i * 1 min. Decision k is taken at candle 600 + k. Its base is that
candle's close; its 1 h move ends at candle 660 + k; its 4 h move and its marked P&L end at
candle 840 + k.
"""

from decimal import Decimal
from pathlib import Path

from application.f31_support import Harness, build, closed_at
from application.f34_support import CountingSource, buy, reports_for, sell, start, step
from papertrading.application.ports import DecisionRecord
from papertrading.domain.agent.evaluation import Outcome

D = Decimal
END_K = 846  # every outcome of the scenario is due at the poll of candle 846

CLOSES = {
    600: "100",
    660: "110",
    840: "120",  # D1 buy 0.5 at 100: base 100, 1 h 110, 4 h 120
    601: "100",
    661: "100.2",
    841: "100.6",  # D2 hold: base 100, 1 h 100.2, 4 h 100.6
    602: "100",
    662: "90",
    842: "90",  # D3 sell 0.5 at 100: base 100, 1 h 90, 4 h 90
    603: "103",  # the close at which a session stopped in the test below is marked
    604: "100",
    664: "100",
    844: "101",  # D4 hold: base 100, 1 h 100, 4 h 101
    605: "105",
    665: "115.5",
    845: "94.5",  # D5 buy 0.2 at 105: base 105, 1 h 115.5, 4 h 94.5
}


def set_closes(h: Harness) -> None:
    for index, close in CLOSES.items():
        h.candles.set_price(index, float(close))


async def play(h: Harness, aid: str, until: int = 99) -> None:
    """The scenario, decision by decision, on the fake clock of the harness."""
    agents = h.agents
    await step(h, 0, ask="100")
    await agents.place(aid, buy("0.5"))
    await agents.log_decision(
        aid, agents.decision_input("buy", "trend up", "0.8", None, "m", 100, 20)
    )
    await step(h, 1, ask="100")
    await agents.log_decision(aid, agents.decision_input("hold", "wait", "0.4", None, "m", 50, 10))
    await step(h, 2, ask="100", bid="100")
    await agents.place(aid, sell("0.5"))
    await agents.log_decision(
        aid, agents.decision_input("sell", "take it", "0.6", None, None, None, None)
    )
    if until <= 3:
        return
    await step(h, 3, ask="103")
    await step(h, 4, ask="100")
    await agents.log_decision(
        aid, agents.decision_input("hold", "flat", "0.9", None, "m", None, None)
    )
    await step(h, 5, ask="105")
    await agents.place(aid, buy("0.2"))
    await agents.log_decision(
        aid, agents.decision_input("buy", "again", "0.2", None, None, None, None)
    )


def rows_of(h: Harness, aid: str) -> list[DecisionRecord]:
    return h.store.all_decisions(aid)


async def test_ac1_outcomes_of_a_hand_built_session(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        set_closes(h)
        aid = await start(h)
        await play(h, aid)
        h.clock.now = closed_at(END_K)
        await h.agents.poll_all()
        reports = reports_for(h)
        await reports.fill(aid, closed_at(END_K))
        rows = rows_of(h, aid)
        assert [r.action for r in rows] == ["buy", "hold", "sell", "hold", "buy"]
        outcomes: list[Outcome] = [r.outcome for r in rows if r.outcome is not None]
        assert len(outcomes) == 5
        d1, d2, d3, d4, d5 = outcomes

        # D1 buy 0.5 at 100 (cash -50, position +0.5), marked at candle 840 = 120:
        # -50 + 0.5 * 120 = +10. Move 1 h: 110 / 100 - 1 = +10%. Move 4 h: 120 / 100 - 1 = +20%.
        # Direction +1 (buy), so both hits.
        assert d1.pnl == D("10")
        assert d1.move_1h == D("10")
        assert d1.move_4h == D("20")
        assert (d1.direction, d1.hit_1h, d1.hit_4h) == (1, True, True)

        # D2 hold, no orders: P&L 0. Move 1 h: 100.2 / 100 - 1 = +0.2%, inside the 0.5% band: hit.
        # Move 4 h: 100.6 / 100 - 1 = +0.6%, outside the band: miss.
        assert d2.pnl == D("0")
        assert d2.move_1h == D("0.2")
        assert d2.move_4h == D("0.6")
        assert (d2.direction, d2.hit_1h, d2.hit_4h) == (0, True, False)

        # D3 sell 0.5 at 100 (cash +50, position -0.5), marked at candle 842 = 90:
        # 50 - 0.5 * 90 = +5. Moves: 90 / 100 - 1 = -10% at 1 h and at 4 h.
        # Direction -1 (sell): -1 * -10 > 0, so both hits.
        assert d3.pnl == D("5")
        assert d3.move_1h == D("-10")
        assert d3.move_4h == D("-10")
        assert (d3.direction, d3.hit_1h, d3.hit_4h) == (-1, True, True)

        # D4 hold: P&L 0. Move 1 h: 100 / 100 - 1 = 0%: hit. Move 4 h: 101 / 100 - 1 = +1%: miss.
        assert d4.pnl == D("0")
        assert d4.move_1h == D("0")
        assert d4.move_4h == D("1")
        assert (d4.direction, d4.hit_1h, d4.hit_4h) == (0, True, False)

        # D5 buy 0.2 at 105 (cash -21, position +0.2), marked at candle 845 = 94.5:
        # -21 + 0.2 * 94.5 = -2.1. Move 1 h: 115.5 / 105 - 1 = +10%: hit.
        # Move 4 h: 94.5 / 105 - 1 = -10%: a buy that fell, so a miss.
        assert d5.pnl == D("-2.1")
        assert d5.move_1h == D("10")
        assert d5.move_4h == D("-10")
        assert (d5.direction, d5.hit_1h, d5.hit_4h) == (1, True, False)

        assert all(o.final and not o.missing for o in outcomes)
    finally:
        await h.close()


async def test_ac2_outcomes_are_null_until_due(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        set_closes(h)
        aid = await start(h)
        await step(h, 0, ask="100")
        await h.agents.place(aid, buy("0.5"))
        await h.agents.log_decision(
            aid, h.agents.decision_input("buy", "go", None, None, None, None, None)
        )
        h.clock.now = closed_at(600)
        await reports_for(h).fill(aid, h.clock.now)
        first = rows_of(h, aid)[0].outcome
        assert first is not None
        assert first.pnl is None and first.move_1h is None and first.move_4h is None
        assert first.hit_1h is None and first.hit_4h is None
        assert first.final is False
        assert first.direction == 1  # known at once from the order, not guessed from prices
    finally:
        await h.close()


async def test_ac2_a_missing_candle_is_recorded_not_guessed(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        set_closes(h)
        aid = await start(h)
        await play(h, aid)
        h.clock.now = closed_at(END_K)
        await h.agents.poll_all()
        # Candle 660 (the 1 h target of D1) is not available from the exchange.
        source = CountingSource(h.candles, hidden=[660])
        reports = reports_for(h, source=source, stored=False)
        await reports.fill(aid, closed_at(END_K))
        d1 = rows_of(h, aid)[0].outcome
        assert d1 is not None
        assert d1.move_1h is None
        assert d1.missing == frozenset({"move_1h"})
        assert d1.final is True
        # The other values of the same decision are still computed: 4 h = +20%, P&L = +10.
        assert d1.move_4h == D("20")
        assert d1.pnl == D("10")
    finally:
        await h.close()


async def test_ac2_a_stopped_session_marks_its_pnl_at_the_stop(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        set_closes(h)
        aid = await start(h)
        await play(h, aid, until=3)
        await step(h, 3, ask="103")
        await h.agents.stop(aid, close=False)  # ended at the poll of candle 603 (close 103)
        h.clock.now = closed_at(END_K)
        await h.agents.poll_all()
        await reports_for(h).fill(aid, closed_at(END_K))
        d1 = rows_of(h, aid)[0].outcome
        assert d1 is not None
        # Marked at the stop, candle 603 = 103: -50 + 0.5 * 103 = +1.5, not the 4 h candle.
        assert d1.pnl == D("1.5")
        assert d1.move_4h == D("20")
        assert d1.final is True
    finally:
        await h.close()


async def test_ac2_after_a_restart_the_outcomes_fill_once_from_stored_candles(
    tmp_path: Path,
) -> None:
    h = await build(tmp_path)
    try:
        set_closes(h)
        aid = await start(h)
        await play(h, aid)
        h.clock.now = closed_at(END_K)
        await h.agents.poll_all()
    finally:
        await h.close()
    # A new process on the same database: nothing in memory, the candles are in the store.
    h2 = await build(tmp_path, now=closed_at(END_K))
    try:
        source = CountingSource(h2.candles)
        after = reports_for(h2, source=source, stored=True)
        written = await after.fill(aid, closed_at(END_K))
        assert written > 0
        assert source.fetches == 0  # every candle came from the store
        assert all(r.outcome is not None and r.outcome.final for r in rows_of(h2, aid))
        again = await reports_for(h2, source=source, stored=True).fill(aid, closed_at(END_K))
        assert again == 0  # filled exactly once
    finally:
        await h2.close()
