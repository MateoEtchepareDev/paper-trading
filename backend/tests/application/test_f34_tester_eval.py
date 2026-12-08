"""F34 tester checks, written independently of the builder's expectations. Every expected number is
worked out by hand in a comment next to its assertion. Candle i opens at BASE + i minutes; a session
started at NOW wakes on candle 600, and `step(h, k)` is the poll of candle 600 + k.

Fee convention used by the paper book (the exchange's usual one): a buy's commission is taken in
the base asset, a sell's in the quote asset. Taker fee 0.1%.
"""

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

from domain.fixtures import BTCUSDT

from application.f31_support import (
    NOW,
    STEP,
    SYMBOL,
    FailingAgentStore,
    FakeCandles,
    Harness,
    at,
    closed_at,
)
from application.f34_support import (
    HOUR_MS,
    CountingSource,
    backtest_market,
    buy,
    reports_for,
    sell,
    start,
    step,
)
from application.paper_support import Clock, make_book
from application.test_run_backtest import FakeSandbox
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.application.agent_reports import AgentReports
from papertrading.application.agents import AgentService
from papertrading.application.live_control import LiveControl
from papertrading.application.ports import DecisionRecord
from papertrading.application.runs import RunRegistry
from papertrading.domain.agent.evaluation import daily_noise_pct, warnings
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.metrics import risk
from papertrading.domain.metrics.returns import period_returns
from papertrading.domain.models import Candle, OrderRequest, OrderType, Side, TimeInForce

D = Decimal
DAY = 86_400_000
PER_YEAR = 365 * DAY / STEP
FEE = D("0.001")


class _NoSandbox:
    async def open(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no strategies in this test")


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(0)


async def build_fee(db_dir: Path, now: int = NOW) -> Harness:
    """The F31 harness, but with a 0.1% taker and maker fee on the paper book."""
    clock = Clock(now)
    db = Database(db_dir / "db.sqlite")
    book, _, _ = make_book(
        db_dir / "db.sqlite",
        clock,
        fees={SYMBOL: FeeSchedule(maker=FEE, taker=FEE)},
        initial={"USDT": D("1000")},
        db=db,
    )
    candles = FakeCandles()
    live = LiveControl(
        book,
        SqliteLiveStore(db),
        _NoSandbox(),  # pyright: ignore[reportArgumentType]
        candles,  # pyright: ignore[reportArgumentType]
        None,
        clock,
        3,
        _sleep,
    )
    store = FailingAgentStore(db)
    agents = AgentService(book, store, candles, clock, live, _sleep)  # pyright: ignore[reportArgumentType]
    return Harness(clock, db, book, agents, candles, store, live)


# Closes by candle index. A decision at candle k has base close c[k], 1 h target c[k+60] and 4 h
# target c[k+240]; the marked P&L uses c[k+240] too.
SCENARIO_CLOSES = {
    600: 100,
    660: 110,
    840: 120,  # D1 buy: base 100, 1 h 110, 4 h 120
    601: 100,
    661: 100.2,
    841: 100.6,  # D2 hold: 1 h +0.2% (inside band), 4 h +0.6% (outside)
    602: 100,
    662: 90,
    842: 90,  # D3 partial sell: 1 h -10%, 4 h -10%
    603: 100,
    663: 100.1,
    843: 100.3,  # D4 hold: 1 h +0.1%, 4 h +0.3%, both inside the band
    604: 100,
    664: 105,
    844: 110,  # D5 limit buy: 1 h +5%, 4 h +10%
    605: 100,
    665: 95,  # D6 cancel of that buy: 1 h -5%; its 4 h candle (845) is not due
}


def set_closes(h: Harness, closes: dict[int, float]) -> None:
    for index, close in closes.items():
        h.candles.set_price(index, close)


async def scenario(h: Harness) -> str:
    """Buy 0.1 BTC at ask 100.5; hold; sell 0.05 at bid 100; hold; limit buy 0.1 at 96 (rests);
    cancel that buy, at candle 605, which is 3 h 59 min before the data end used by the test."""
    set_closes(h, SCENARIO_CLOSES)
    aid = await start(h, quote="200")
    await step(h, 0, ask="100.5")
    await h.agents.place(aid, buy("0.1"))  # fills at 100.5: quote 10.05, fee 0.0001 BTC
    await h.agents.log_decision(
        aid, h.agents.decision_input("buy", "trend up", "0.8", None, "m", 10, 5)
    )
    await step(h, 1, ask="100")
    await h.agents.log_decision(
        aid, h.agents.decision_input("hold", "wait", "0.4", None, "m", 1, 1)
    )
    await step(h, 2, ask="100", bid="100")
    await h.agents.place(aid, sell("0.05"))  # fills at bid 100: quote 5, fee 0.005 USDT
    await h.agents.log_decision(
        aid, h.agents.decision_input("sell", "take some", "0.6", None, None, None, None)
    )
    await step(h, 3, ask="100")
    await h.agents.log_decision(
        aid, h.agents.decision_input("hold", "flat", "0.9", None, None, None, None)
    )
    await step(h, 4, ask="100", bid="100")
    resting = await h.agents.place(
        aid,
        OrderRequest(
            SYMBOL,
            Side.BUY,
            OrderType.LIMIT,
            quantity=D("0.1"),
            price=D("96"),
            time_in_force=TimeInForce.GTC,
        ),
    )  # below the market: rests, no fill
    await h.agents.log_decision(
        aid, h.agents.decision_input("buy", "limit", "0.7", None, None, None, None)
    )
    await step(h, 5, ask="100", bid="100")
    await h.agents.cancel(aid, resting[0].order_id)
    await h.agents.log_decision(
        aid, h.agents.decision_input("cancel", "give up", "0.5", None, None, None, None)
    )
    return aid


def by_action(h: Harness, aid: str) -> list[tuple[str, DecisionRecord]]:
    return [(r.action, r) for r in h.store.all_decisions(aid)]


async def test_check1_outcomes_match_hand_numbers(tmp_path: Path) -> None:
    h = await build_fee(tmp_path)
    try:
        aid = await scenario(h)
        now = closed_at(844)  # the 4 h of the decisions at 600 to 604 is due; 605's is not
        await reports_for(h, stored=True).fill(aid, now)
        rows = by_action(h, aid)
        assert [a for a, _ in rows] == ["buy", "hold", "sell", "hold", "buy", "cancel"]
        d1, d2, d3, d4, d5, d6 = (r.outcome for _, r in rows)
        assert d1 is not None and d2 is not None and d3 is not None
        assert d4 is not None and d5 is not None and d6 is not None

        # D1 buy: held 0.1 - 0.0001 (base fee) = 0.0999 BTC; cash -10.05 USDT.
        # Marked at 120: -10.05 + 0.0999 * 120 = -10.05 + 11.988 = 1.938.
        # 1 h: 110/100 - 1 = +10%; 4 h: 120/100 - 1 = +20%. Direction +1: both hit.
        assert d1.pnl == D("1.938")
        assert d1.move_1h == D("10") and d1.move_4h == D("20")
        assert (d1.direction, d1.hit_1h, d1.hit_4h) == (1, True, True)

        # D2 hold, no fills: pnl 0. 1 h: +0.2%, inside the 0.5% band: hit.
        # 4 h: +0.6%, outside the band: miss.
        assert d2.pnl == D("0")
        assert d2.move_1h == D("0.2") and d2.move_4h == D("0.6")
        assert (d2.direction, d2.hit_1h, d2.hit_4h) == (0, True, False)

        # D3 partial sell 0.05 at 100: cash +5 - 0.005 fee = 4.995; position -0.05.
        # Marked at 90: 4.995 - 0.05 * 90 = 4.995 - 4.5 = 0.495.
        # 1 h and 4 h: -10%. Direction -1: both hit.
        assert d3.pnl == D("0.495")
        assert d3.move_1h == D("-10") and d3.move_4h == D("-10")
        assert (d3.direction, d3.hit_1h, d3.hit_4h) == (-1, True, True)

        # D4 hold: pnl 0. 1 h +0.1% and 4 h +0.3%: both inside the band, both hit.
        assert d4.pnl == D("0")
        assert d4.move_1h == D("0.1") and d4.move_4h == D("0.3")
        assert (d4.direction, d4.hit_1h, d4.hit_4h) == (0, True, True)

        # D5 limit buy 0.1 at 96 never filled: pnl 0. 1 h +5%, 4 h +10%: both hit (direction +1).
        assert d5.pnl == D("0")
        assert d5.move_1h == D("5") and d5.move_4h == D("10")
        assert (d5.direction, d5.hit_1h, d5.hit_4h) == (1, True, True)

        # D6 cancel of a buy: direction -1. 1 h: 95/100 - 1 = -5%: hit. The 4 h target is
        # candle 845, due at 4 h after 605, so at 3 h 59 min the 4 h values are null.
        assert d6.direction == -1
        assert d6.move_1h == D("-5") and d6.hit_1h is True
        assert d6.move_4h is None and d6.hit_4h is None and d6.pnl is None
        assert not d6.final
    finally:
        await h.close()


async def test_check1_a_missing_4h_candle_is_null_not_interpolated(tmp_path: Path) -> None:
    h = await build_fee(tmp_path)
    try:
        aid = await scenario(h)
        # Candle 840 (D1's 4 h target and mark) is not on the exchange.
        source = CountingSource(h.candles, hidden=[840])
        h.clock.now = closed_at(844)  # the fetch path only takes candles closed by the clock
        await reports_for(h, source=source, stored=False).fill(aid, closed_at(844))
        d1 = h.store.all_decisions(aid)[0].outcome
        assert d1 is not None
        assert d1.move_4h is None and d1.hit_4h is None and d1.pnl is None
        assert {"move_4h", "pnl"} <= d1.missing
        # The 1 h value of the same decision is still computed: +10%.
        assert d1.move_1h == D("10") and d1.hit_1h is True
    finally:
        await h.close()


async def test_check2_restart_fills_once_with_the_same_values(tmp_path: Path) -> None:
    h = await build_fee(tmp_path)
    try:
        aid = await scenario(h)
        # Partly filled: at closed_at(700) only the 1 h values of decisions 600 to 660 are due.
        await reports_for(h, stored=True).fill(aid, closed_at(700))
        partial = [r.outcome for r in h.store.all_decisions(aid)]
        assert partial[0] is not None and partial[0].move_1h == D("10")
        assert partial[0].move_4h is None and partial[0].pnl is None
    finally:
        await h.close()
    h2 = await build_fee(tmp_path, now=closed_at(844))
    try:
        set_closes(h2, SCENARIO_CLOSES)  # the exchange's candles, not the database's
        reports = reports_for(h2, stored=True)
        first = await reports.fill(aid, closed_at(844))
        rows = h2.store.all_decisions(aid)
        assert len(rows) == 6  # no duplicate rows
        assert first > 0
        assert rows[0].outcome is not None and rows[0].outcome.pnl == D("1.938")
        assert rows[2].outcome is not None and rows[2].outcome.pnl == D("0.495")
        assert rows[4].outcome is not None and rows[4].outcome.move_4h == D("10")
        assert await reports.fill(aid, closed_at(844)) == 0  # the second fill writes nothing
        assert len(h2.store.all_decisions(aid)) == 6
    finally:
        await h2.close()


async def test_check3_calibration_boundaries_and_cost_totals(tmp_path: Path) -> None:
    h = await build_fee(tmp_path)
    try:
        set_closes(h, {841: 101})  # the 4 h move of the second hold is +1%: a miss
        aid = await start(h, quote="200")
        # Holds at candles 600 to 603 with confidences 0.5, 0.75, 0.76, 0.49 and tokens 10..40 in,
        # 1..4 out. Every other close is 100, so a hold is a hit unless its 4 h move is outside
        # the band (only 601's, which is +1%).
        confidences = ["0.5", "0.75", "0.76", "0.49"]
        for k, conf in enumerate(confidences):
            await step(h, k)
            await h.agents.log_decision(
                aid,
                h.agents.decision_input("hold", "wait", conf, None, "m", 10 * (k + 1), k + 1),
            )
        h.clock.now = closed_at(843)  # the last 4 h target, candle 843, is due
        report = await reports_for(h, stored=True).report(aid)
        dec = report["decisions"]
        assert dec["count"] == 4
        # 4 h hits: 0.5 yes, 0.75 no (+1%), 0.76 yes, 0.49 yes: 3 of 4 = 75%.
        assert dec["hit_rate_4h"] == {"hits": 3, "count": 4, "pct": 75.0}
        # Average confidence: (0.5 + 0.75 + 0.76 + 0.49) / 4 = 2.5 / 4 = 0.625.
        assert dec["average_confidence"] == 0.625
        cal = dec["calibration"]
        # below 0.5: 0.49 alone, a hit: 1 of 1.
        assert cal["below_0.5"] == {"hits": 1, "count": 1, "pct": 100.0}
        # 0.5 to 0.75, both ends included: 0.5 (hit) and 0.75 (miss): 1 of 2 = 50%.
        assert cal["0.5_to_0.75"] == {"hits": 1, "count": 2, "pct": 50.0}
        # above 0.75: 0.76, a hit: 1 of 1.
        assert cal["above_0.75"] == {"hits": 1, "count": 1, "pct": 100.0}
        # Sign test on 3 hits of 4: two-sided, P = 2 * (1 + 4) / 16 = 0.625.
        assert abs(report["significance"]["sign_test_p"] - 0.625) < 1e-12
        # Cost: tokens in 10 + 20 + 30 + 40 = 100; out 1 + 2 + 3 + 4 = 10.
        journal = h.store.all_decisions(aid)
        assert report["cost"]["tokens_in"] == 100 == sum(d.tokens_in or 0 for d in journal)
        assert report["cost"]["tokens_out"] == 10 == sum(d.tokens_out or 0 for d in journal)
        # F07 parity on the forward curve: Sharpe of the same equity points.
        points = h.store.equity(aid)
        values = [float(p.equity) for p in points]
        assert report["forward"]["sharpe"] == risk.sharpe(period_returns(values), 0.0, PER_YEAR)
    finally:
        await h.close()


async def test_check4_buy_and_hold_two_symbols_with_their_own_fees() -> None:
    """Two symbols, budget 200 split 100 / 100, BTC 100 to 110 with 0.1% fees, ETH 2000 to 1800
    with 0.2% fees. Final: 100 * 0.999^2 * 110/100 + 100 * 0.998^2 * 1800/2000
    = 100 * 0.998001 * 1.1 + 100 * 0.996004 * 0.9 = 109.78011 + 89.64036 = 199.42047.
    Return: 199.42047 / 200 - 1 = -0.289765%."""

    closes = {
        "BTCUSDT": {599: 100.0, 699: 110.0},
        "ETHUSDT": {599: 2000.0, 699: 1800.0},
    }
    fees = {"BTCUSDT": FeeSchedule(taker=D("0.001")), "ETHUSDT": FeeSchedule(taker=D("0.002"))}

    class TwoSymbols:
        def read_stored(self, symbol: str, timeframe: str, start: int, end: int) -> list[Candle]:
            return [
                Candle(t=at(i), o=c, h=c, l=c, c=c, v=1.0)
                for i, c in closes[symbol].items()
                if start <= at(i) < end
            ]

        async def symbol_info(self, symbol: str) -> Any:
            return BTCUSDT

        async def fees(self) -> dict[str, FeeSchedule]:
            return fees

    reports = AgentReports(
        None,  # pyright: ignore[reportArgumentType]
        TwoSymbols(),  # pyright: ignore[reportArgumentType]
        FakeCandles(),  # pyright: ignore[reportArgumentType]
        None,
        None,  # pyright: ignore[reportArgumentType]
        None,  # pyright: ignore[reportArgumentType]
        RunRegistry(),
        lambda: 0,
    )
    got = await reports._buy_and_hold(  # pyright: ignore[reportPrivateUsage]
        ["BTCUSDT", "ETHUSDT"], D("200"), "1m", at(600), at(700)
    )
    assert got is not None
    pct, final = got
    assert final == D("199.42047")
    assert abs(pct - (-0.289765)) < 1e-6


async def test_check5_warnings_at_their_thresholds() -> None:
    # 29 scored decisions: warned, with the number. 30: not warned.
    assert warnings(29, 5.0, None, None, 0) == ["29 decisions: too few to tell skill from luck"]
    assert warnings(30, 5.0, None, None, 0) == []
    # 2.9 days: warned with 2.9. 3.0 days: not warned.
    assert warnings(30, 2.9, None, None, 0) == ["2.9 days of forward data: too few to judge"]
    assert warnings(30, 3.0, None, None, 0) == []
    # Excess 0.4 with noise 0.5: inside, so "beats ... by 0.40%". Excess -0.4: "trails".
    assert warnings(30, 5.0, 0.4, 0.5, 0) == [
        "beats buy-and-hold by 0.40%, inside the noise (one standard error is 0.50%)"
    ]
    assert warnings(30, 5.0, -0.4, 0.5, 0) == [
        "trails buy-and-hold by 0.40%, inside the noise (one standard error is 0.50%)"
    ]
    # Excess 0.6 with noise 0.5: outside, no warning. Excess equal to the noise: outside too.
    assert warnings(30, 5.0, 0.6, 0.5, 0) == []
    assert warnings(30, 5.0, 0.5, 0.5, 0) == []
    # Missing outcomes are named with their count.
    assert warnings(30, 5.0, None, None, 2) == ["2 decision outcome(s) have missing candles"]


async def test_check5_daily_noise_is_one_standard_error_of_day_returns() -> None:
    # Day-end equities 100, 101, 100, 102: daily returns 0.01, -0.00990099, 0.02. Their mean is
    # 0.02009901 / 3 = 0.00669967. Squared deviations: 0.00330033^2 + 0.01660066^2 +
    # 0.01330033^2 = 0.0000108922 + 0.0002755819 + 0.0001768988 = 0.0004633729. Divided by 2
    # (n - 1): 0.00023168645; sqrt = 0.0152213; times sqrt(3) = 0.0263640 -> 2.6364%.
    from papertrading.domain.engine.step import EquityPoint

    day = 86_400_000
    points = [
        EquityPoint(time=day * n + 1000, equity=D(str(v)))
        for n, v in enumerate([100, 101, 100, 102])
    ]
    noise = daily_noise_pct(points)
    assert noise is not None
    assert abs(noise - 2.6364) < 1e-3


async def test_check6_compare_row_ending_at_window_start_is_excluded(tmp_path: Path) -> None:
    h = await build_fee(tmp_path)
    try:
        set_closes(h, SCENARIO_CLOSES)
        aid = await start(h, quote="200")
        await step(h, 0, ask="100")
        await h.agents.stop(aid, close=False)
        record = h.store.load(aid)
        assert record is not None
        ended = record.state.ended
        assert ended is not None
        reports = reports_for(h)
        # Window starting exactly at the end: periods [created, ended) and [start, end) do not
        # overlap, so the session is not listed.
        at_edge = await reports.compare(SYMBOL, ended, ended + HOUR_MS, False)
        assert [r["id"] for r in at_edge["rows"]] == []
        # One millisecond earlier, they overlap and the row is listed.
        inside = await reports.compare(SYMBOL, ended - 1, ended + HOUR_MS, False)
        assert [r["id"] for r in inside["rows"]] == [aid]
        assert inside["rows"][0]["kind"] == "trade"
    finally:
        await h.close()


async def _snapshot(h: Harness) -> dict[str, int]:
    names = [r["name"] for r in h.db.query("SELECT name FROM sqlite_master WHERE type='table'")]
    return {n: int(h.db.query(f'SELECT COUNT(*) AS n FROM "{n}"')[0]["n"]) for n in names}


async def test_check7_report_and_compare_do_not_write(tmp_path: Path) -> None:
    h = await build_fee(tmp_path)
    try:
        aid = await scenario(h)
        reports = reports_for(h, stored=True)
        await reports.report(aid)  # the first report may fill outcomes: that is allowed
        before = await _snapshot(h)
        decisions_before = h.store.all_decisions(aid)
        await reports.compare(SYMBOL, NOW - HOUR_MS, NOW + 10 * HOUR_MS, True)
        assert await _snapshot(h) == before
        assert h.store.all_decisions(aid) == decisions_before
    finally:
        await h.close()


async def test_check4_strategy_baseline_is_not_an_attempt_and_not_saved(tmp_path: Path) -> None:
    fake = FakeCandles()
    candles = [fake.candle(i) for i in range(100, 847)]
    bought, sold = at(601), at(700)

    def strategy(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        if candle.t == bought:
            return [{"symbol": SYMBOL, "side": "BUY", "type": "MARKET", "quote_order_qty": "100"}]
        if candle.t == sold and view.base_total > 0:
            return [
                {
                    "symbol": SYMBOL,
                    "side": "SELL",
                    "type": "MARKET",
                    "quantity": str(view.base_total),
                }
            ]
        return []

    market = backtest_market(candles, closed_at(846))
    h = await build_fee(tmp_path)
    try:
        set_closes(h, SCENARIO_CLOSES)
        aid = await start(h, quote="200")
        h.clock.now = closed_at(846)
        await h.agents.poll_all()
        reports = reports_for(
            h,
            backtest_market=market,
            sandbox=FakeSandbox(strategy),  # pyright: ignore[reportArgumentType]
        )
        await reports.report(aid)  # the forward report, before any baseline
        before = await _snapshot(h)
        report = await reports.report(aid, "trend@2")
        baseline = report["baselines"]["strategy"]
        assert baseline is not None and baseline["error"] is None
        # Not saved as a run and not counted as an F12 attempt: the tables are unchanged.
        after = await _snapshot(h)
        assert after["runs"] == before["runs"]
        assert after["attempts"] == before["attempts"]
    finally:
        await h.close()
