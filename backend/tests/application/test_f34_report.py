"""F34 session report (AC3, AC4, AC5): the equity metrics equal F07's functions on the same curve,
the hit rates and calibration match hand counts, the cost matches the journal, buy-and-hold matches
a hand computation with fees, the strategy baseline equals a separate F10 backtest, and the
warnings appear with their numbers. The scenario is the one in test_f34_outcomes.py.
"""

from decimal import Decimal
from pathlib import Path

import pytest

from application.f31_support import NOW, SYMBOL, FakeCandles, Harness, at, build, closed_at
from application.f34_support import TAKER, backtest_market, reports_for, start
from application.test_f34_outcomes import END_K, play, set_closes
from application.test_run_backtest import FakeSandbox
from papertrading.application.agent_reports import AgentReports
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRegistry
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.metrics import risk
from papertrading.domain.metrics.returns import pct_change, period_returns
from papertrading.domain.models import Candle

D = Decimal
DAY = 86_400_000
PER_YEAR = 365 * DAY / 60_000


async def played(tmp_path: Path) -> tuple[Harness, str, AgentReports]:
    h = await build(tmp_path)
    set_closes(h)
    aid = await start(h)
    await play(h, aid)
    h.clock.now = closed_at(END_K)
    await h.agents.poll_all()
    return h, aid, reports_for(h)


async def test_ac3_forward_metrics_are_f07_on_the_same_curve(tmp_path: Path) -> None:
    h, aid, reports = await played(tmp_path)
    try:
        report = await reports.report(aid)
        points = h.store.equity(aid)
        values = [float(p.equity) for p in points]
        times = [p.time for p in points]
        returns = period_returns(values)
        drawdown = risk.max_drawdown(times, values)
        assert drawdown is not None
        fwd = report["forward"]
        assert fwd["sharpe"] == risk.sharpe(returns, 0.0, PER_YEAR)
        assert fwd["sortino"] == risk.sortino(returns, 0.0, PER_YEAR)
        assert fwd["max_drawdown_pct"] == drawdown.max_pct
        # The return is measured from the 200 USDT budget to the last equity sample.
        assert fwd["return_pct"] == pytest.approx(pct_change(200.0, values[-1]))
    finally:
        await h.close()


async def test_ac3_hit_rates_and_calibration_match_hand_counts(tmp_path: Path) -> None:
    h, aid, reports = await played(tmp_path)
    try:
        report = await reports.report(aid)
        dec = report["decisions"]
        assert dec["by_action"] == {"buy": 2, "hold": 2, "sell": 1}
        assert dec["count"] == 5
        # 1 h: every call was right (D1, D2, D3, D4 and D5 hit): 5 of 5.
        assert dec["hit_rate_1h"] == {"hits": 5, "count": 5, "pct": 100.0}
        # 4 h: D1 and D3 hit; D2, D4 and D5 missed: 2 of 5 = 40%.
        assert dec["hit_rate_4h"] == {"hits": 2, "count": 5, "pct": 40.0}
        # Confidences 0.8, 0.4, 0.6, 0.9, 0.2: average 2.9 / 5 = 0.58.
        assert dec["average_confidence"] == pytest.approx(0.58)
        cal = dec["calibration"]
        # below 0.5: D2 (0.4, miss) and D5 (0.2, miss): 0 of 2.
        assert cal["below_0.5"] == {"hits": 0, "count": 2, "pct": 0.0}
        # 0.5 to 0.75: D3 (0.6, hit): 1 of 1.
        assert cal["0.5_to_0.75"] == {"hits": 1, "count": 1, "pct": 100.0}
        # above 0.75: D1 (0.8, hit) and D4 (0.9, miss): 1 of 2.
        assert cal["above_0.75"] == {"hits": 1, "count": 2, "pct": 50.0}
        # Two hits of five at a 50% chance: the exact two-sided sign test gives 1.0.
        assert report["significance"]["hits"] == 2
        assert report["significance"]["trials"] == 5
        assert report["significance"]["sign_test_p"] == pytest.approx(1.0)
    finally:
        await h.close()


async def test_ac3_cost_totals_match_the_journal(tmp_path: Path) -> None:
    h, aid, reports = await played(tmp_path)
    try:
        report = await reports.report(aid)
        journal = h.store.all_decisions(aid)
        cost = report["cost"]
        # Tokens in the journal: 100 + 50 in, 20 + 10 out. No thinking time was logged.
        assert cost["tokens_in"] == sum(d.tokens_in or 0 for d in journal) == 150
        assert cost["tokens_out"] == sum(d.tokens_out or 0 for d in journal) == 30
        assert cost["model_calls"] == sum(d.model_calls for d in journal) == 0
        assert cost["thinking_ms"] == 0
        assert cost["refusals_by_limit"] == {}
    finally:
        await h.close()


async def test_ac4_buy_and_hold_equals_a_hand_computation_with_fees(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        set_closes(h)
        aid = await start(h, quote="200")
        h.candles.set_price(846, 110.0)  # the last candle of the period closes at 110
        h.clock.now = closed_at(846)
        await h.agents.poll_all()
        report = await reports_for(h).report(aid)
        bh = report["baselines"]["buy_and_hold"]
        # First close 100 (candle 600, where the session starts), last close 110 (candle 846).
        # 200 * (1 - 0.001)^2 * 110 / 100 = 200 * 0.998001 * 1.1 = 219.56022
        assert D(bh["final"]) == D("219.56022")
        assert bh["return_pct"] == pytest.approx(9.78011)
        assert D("0.001") == TAKER
    finally:
        await h.close()


def _one_trade(fake: FakeCandles) -> tuple[list[Candle], object]:
    candles = [fake.candle(i) for i in range(100, 847)]
    bought, sold = at(601), at(700)

    def strategy(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        if candle.t == bought:
            return [{"symbol": SYMBOL, "side": "BUY", "type": "MARKET", "quote_order_qty": "100"}]
        if candle.t == sold and view.base_total > 0:
            qty = str(view.base_total)
            return [{"symbol": SYMBOL, "side": "SELL", "type": "MARKET", "quantity": qty}]
        return []

    return candles, strategy


async def test_ac4_strategy_baseline_equals_a_separate_f10_backtest(tmp_path: Path) -> None:
    fake = FakeCandles()
    candles, strategy = _one_trade(fake)
    now = closed_at(846)
    market = backtest_market(candles, now)
    h = await build(tmp_path)
    try:
        set_closes(h)
        aid = await start(h, quote="200")
        h.clock.now = now
        await h.agents.poll_all()
        reports = reports_for(
            h,
            backtest_market=market,
            sandbox=FakeSandbox(strategy),  # pyright: ignore[reportArgumentType]
            saved=(("trend", 2),),
        )
        report = await reports.report(aid, "trend@2")
        baseline = report["baselines"]["strategy"]
        assert baseline is not None and baseline["error"] is None
        # The same version, period and budget, through a separate F10 backtest.
        separate = RunBacktest(
            market,
            FakeSandbox(strategy),  # pyright: ignore[reportArgumentType]
            RunRegistry(),
            lambda: now,
        )
        run = await separate.execute(
            BacktestRequest(
                code="# trend@2\n",
                symbol=SYMBOL,
                timeframe="1m",
                start=NOW,
                end=report["period"]["end"],
                initial_quote=D("200"),
                strategy="trend",
                strategy_version=2,
            )
        )
        assert run.metrics is not None
        m = run.metrics
        got = baseline["metrics"]
        assert got["total_return_pct"] == m.total_return_pct
        assert got["buy_and_hold_return_pct"] == m.buy_and_hold_return_pct
        assert got["max_drawdown_pct"] == m.max_drawdown_pct
        assert got["sharpe"] == m.sharpe
        assert got["sortino"] == m.sortino
        assert got["calmar"] == m.calmar
        assert got["trades"] == m.trades_all.trades
        assert got["win_rate_pct"] == m.trades_all.win_rate_pct
        assert got["profit_factor"] == m.trades_all.profit_factor
        assert got["fees_paid"] == m.fees_paid
        assert got["final_equity"] == m.final_equity
    finally:
        await h.close()


async def test_ac5_warnings_carry_their_numbers(tmp_path: Path) -> None:
    h, aid, reports = await played(tmp_path)
    try:
        report = await reports.report(aid)
        notes = report["warnings"]
        assert "5 decisions: too few to tell skill from luck" in notes
        assert any(text.endswith("days of forward data: too few to judge") for text in notes)
    finally:
        await h.close()
