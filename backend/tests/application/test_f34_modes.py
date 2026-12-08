"""F34 across the three modes: a supervisor's start decision gets its child's P&L (AC1), and the
compare takes one table of strategy runs, trade sessions and supervisor sessions for the periods
that overlap the asked symbol and window, with backtests only on request (AC6)."""

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from application.f31_support import NOW, SYMBOL, closed_at, request
from application.f33_support import TREND, build_supervised, buy_all_at, code_of, supervise_request
from application.f34_support import reports_for
from papertrading.application.live_control import StartRequest
from papertrading.application.runs import RunQuery, RunRow
from papertrading.application.supervisor import ChildRequest

D = Decimal
HOUR_MS = 3_600_000
TREND_CODE = code_of(TREND, 2)


@dataclass
class HistoryIndex:
    """Stands in for the saved backtests: one finished run on the symbol."""

    rows: list[RunRow]

    async def search(self, query: RunQuery) -> tuple[list[RunRow], int]:
        found = [r for r in self.rows if r.symbol == query.symbol]
        return found, len(found)


def history_row(start: int, end: int) -> RunRow:
    return RunRow(
        run_id="r-hist01",
        created=start,
        status="done",
        strategy="trend",
        strategy_version=2,
        symbol=SYMBOL,
        timeframe="1m",
        start=start,
        end=end,
        params={},
        total_return_pct=3.5,
        buy_and_hold_return_pct=1.0,
        max_drawdown_pct=-4.0,
        sharpe=0.7,
        sortino=0.9,
        calmar=1.1,
        round_trips=4,
        win_rate_pct=50.0,
        profit_factor=1.4,
        warnings=0,
    )


async def test_ac1_a_supervisor_start_decision_gets_its_childs_pnl(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        s.registry.add(TREND, 2, "R-trend")
        agent = (await s.agents.start(supervise_request(quote="300"))).record.config.agent_id
        # The child is funded with 100 USDT; it buys 1 BTC at the candle-600 ask of 100.
        child = await s.supervisor.start_child(
            agent,
            ChildRequest(strategy=TREND, version=2, quote=D(100), params={"fast": 10}),
        )
        await s.tick(600, ask="100")
        assert s.ledger_net(f"live:{child.record.config.run_id}", "BTC") == D("1")
        # The decision that started it: its child's P&L is marked 4 h later.
        await s.agents.log_decision(
            agent,
            s.agents.decision_input(
                "start", "trend child", "0.7", None, None, None, None, "supervise"
            ),
        )
        s.candles.set_price(840, 120.0)  # candle 840 closes at 4 h after the decision: 120
        now = closed_at(846)
        s.clock.now = now
        await reports_for(s).fill(agent, now)
        start_row = s.store.all_decisions(agent)[0]
        assert start_row.action == "start"
        assert start_row.children == (child.record.config.run_id,)
        outcome = start_row.outcome
        assert outcome is not None
        # Child: bought 1 BTC for 100 USDT (cash -100, position +1), marked at 120:
        # -100 + 1 * 120 = +20. The move from 100 to 120 is +20%, a buy-side hit.
        assert outcome.pnl == D("20")
        assert outcome.move_4h == D("20")
        assert outcome.direction == 1
        assert outcome.hit_4h is True
    finally:
        await s.close()


async def test_ac6_compare_one_table_overlapping_periods_only(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        s.registry.add(TREND, 2, "R-trend")
        trade = (await s.agents.start(request("200", timeframe="1m"))).record.config.agent_id
        supervisor = (await s.agents.start(supervise_request(quote="300"))).record.config.agent_id
        live = await s.live.start(
            StartRequest(symbol=SYMBOL, timeframe="1m", quote=D(10), code=TREND_CODE)
        )
        await s.tick(600, ask="100")
        await s.agents.stop(trade, close=False)  # ended at the poll of candle 600
        ended = s.clock.now
        reports = reports_for(s)
        wide = await reports.compare(SYMBOL, NOW - HOUR_MS, NOW + HOUR_MS, False)
        kinds = {row["kind"]: row for row in wide["rows"]}
        assert set(kinds) == {"trade", "supervise", "strategy"}
        assert {row["id"] for row in wide["rows"]} == {trade, supervisor, live.record.config.run_id}
        for row in wide["rows"]:
            assert {
                "period",
                "return_pct",
                "max_drawdown_pct",
                "sharpe",
                "excess_pct",
            } <= row.keys()
            assert isinstance(row["warnings"], list)
        assert kinds["trade"]["decisions"] == 0
        assert kinds["strategy"]["decisions"] is None

        # After the trade session ended, only the running ones overlap a later window.
        s.clock.now = ended + 2 * HOUR_MS
        later = await reports.compare(SYMBOL, ended + 60_000, ended + HOUR_MS, False)
        assert {row["id"] for row in later["rows"]} == {supervisor, live.record.config.run_id}

        # A window after every period has no rows, and another symbol has none either.
        assert (await reports.compare(SYMBOL, NOW + 5 * HOUR_MS, NOW + 6 * HOUR_MS, False))[
            "rows"
        ] == []
        assert (await reports.compare("ETHUSDT", NOW - HOUR_MS, NOW + HOUR_MS, False))["rows"] == []
    finally:
        await s.close()


async def test_ac6_backtests_only_on_request_and_labelled_history(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        s.registry.add(TREND, 2, "R-trend")
        await s.agents.start(request("200", timeframe="1m"))
        reports = reports_for(s, registry=HistoryIndex([history_row(NOW, NOW + HOUR_MS)]))
        without = await reports.compare(SYMBOL, NOW - HOUR_MS, NOW + 2 * HOUR_MS, False)
        assert all(row["kind"] != "backtest" for row in without["rows"])
        with_history = await reports.compare(SYMBOL, NOW - HOUR_MS, NOW + 2 * HOUR_MS, True)
        history = [row for row in with_history["rows"] if row["kind"] == "backtest"]
        assert len(history) == 1
        assert history[0]["history"] is True
        assert history[0]["label"].startswith("history")
        assert history[0]["excess_pct"] == 2.5  # 3.5 return - 1.0 buy-and-hold
    finally:
        await s.close()
