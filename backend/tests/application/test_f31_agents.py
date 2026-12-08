"""F31 agent sessions at the application layer: lifecycle, isolation, limits, journal, wake-ups."""

from decimal import Decimal
from pathlib import Path

import pytest

from application.f31_support import (
    BASE,
    NOW,
    STEP,
    SYMBOL,
    build,
    index_at,
    request,
)
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.domain.agent.journal import check_decision
from papertrading.domain.errors import DomainError
from papertrading.domain.models import OrderRequest, OrderType, Side

D = Decimal
HOUR = 3_600_000
DAY = 86_400_000


def buy(quantity: str) -> OrderRequest:
    return OrderRequest(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D(quantity))


def sell(quantity: str) -> OrderRequest:
    return OrderRequest(SYMBOL, Side.SELL, OrderType.MARKET, quantity=D(quantity))


def refusal(exc: pytest.ExceptionInfo[DomainError]) -> dict[str, object]:
    info = exc.value.info
    assert info.code == "agent_limit"
    assert info.hint
    return {"code": info.code, "hint": info.hint, **dict(info.details or {})}


async def test_start_reserves_exactly_the_budget_and_stop_releases_it(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent = f"agent:{view.record.config.agent_id}"
        assert h.spot("USDT") == D("800")
        assert h.paper.wallets.reserved(agent).balance("USDT").free == D("200")
        assert view.record.state.status == "running"
        result = await h.agents.stop(view.record.config.agent_id, close=False)
        assert result.view.record.state.status == "stopped"
        assert h.spot("USDT") == D("1000")
        assert agent not in h.paper.wallets.sub_wallets()
    finally:
        await h.close()


async def test_stop_with_close_sells_the_position_back_to_quote(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        await h.agents.place(agent_id, buy("0.5"))
        result = await h.agents.stop(agent_id, close=True)
        assert result.view.record.state.status == "stopped"
        assert f"agent:{agent_id}" not in h.paper.wallets.sub_wallets()
        assert h.spot("BTC") == D("0")
        # Sold at the bid (99.9) after buying at the ask (100): the spread costs 0.05.
        assert h.spot("USDT") == D("999.95")
    finally:
        await h.close()


async def test_agent_orders_never_touch_spot_and_manual_trades_reconcile(tmp_path: Path) -> None:
    h = await build(tmp_path, initial={"USDT": D("1000"), "BTC": D("2")})
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        await h.agents.place(agent_id, buy("0.5"))
        assert h.spot("BTC") == D("2")
        await Trading(h.paper).place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("1")))
        assert h.spot("BTC") == D("3")
        await h.agents.stop(agent_id, close=True)
        assert h.spot("BTC") == D("3")
    finally:
        await h.close()


async def test_max_agents_caps_how_many_sessions_run(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        h.agents.set_max_agents(1)
        await h.agents.start(request("100"))
        with pytest.raises(DomainError) as exc:
            await h.agents.start(request("100"))
        assert exc.value.info.code == "agents_limit"
    finally:
        await h.close()


async def test_order_size_limit_passes_at_the_boundary_and_refuses_just_past_it(
    tmp_path: Path,
) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        # max_order_pct is 30 of a 200 budget: 60 USDT at a price of 100 is the boundary.
        await h.agents.place(agent_id, buy("0.6"))
        with pytest.raises(DomainError) as exc:
            await h.agents.place(agent_id, buy("0.61"))
        detail = refusal(exc)
        assert detail["limit"] == "max_order_pct"
    finally:
        await h.close()


async def test_five_refusals_in_an_hour_pause_the_session(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        for _ in range(5):
            with pytest.raises(DomainError):
                await h.agents.place(agent_id, buy("5"))
        state = (await h.agents.view(agent_id)).record.state
        assert state.status == "paused"
        assert state.pause_reason == "limit_hits"
    finally:
        await h.close()


async def test_daily_loss_pauses_and_resumes_at_utc_midnight(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200", limits={"daily_loss_pct": "3"}))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        await h.agents.place(agent_id, buy("0.5"))
        # The price falls to 80: equity is 190 against a 200 start, a 5% loss on the day.
        await h.tick(601, ask="80", bid="79.9")
        state = (await h.agents.view(agent_id)).record.state
        assert state.status == "paused"
        assert state.pause_reason == "daily_loss"
        midnight = (h.clock.now // DAY + 1) * DAY + 1_000
        await h.tick(index_at(midnight), ask="80", bid="79.9")
        state = (await h.agents.view(agent_id)).record.state
        assert state.status == "running"
    finally:
        await h.close()


async def test_total_loss_stops_the_session_and_sells(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200", limits={"total_loss_pct": "5"}))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        await h.agents.place(agent_id, buy("0.5"))
        await h.tick(601, ask="50", bid="49.9")
        state = (await h.agents.view(agent_id)).record.state
        assert state.status == "stopped"
        assert h.spot("BTC") == D("0")
    finally:
        await h.close()


async def test_the_llm_can_only_tighten_and_the_person_loosens(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        tighter = await h.agents.tighten(agent_id, {"max_order_pct": "10"})
        assert tighter.record.config.limits.max_order_pct == D("10")
        with pytest.raises(DomainError):
            await h.agents.tighten(agent_id, {"max_order_pct": "50"})
        looser = await h.agents.loosen(agent_id, {"max_order_pct": "50"})
        assert looser.record.config.limits.max_order_pct == D("50")
    finally:
        await h.close()


async def test_log_decision_links_orders_and_refuses_long_reasoning(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        await h.agents.place(agent_id, buy("0.1"))
        record = await h.agents.log_decision(
            agent_id,
            check_decision("buy", "trend is up", "0.6", None, "qwen", 10, 20),
        )
        assert len(record.orders_placed) == 1
        with pytest.raises(DomainError) as exc:
            check_decision("hold", "x" * 601, None, None, None, None, None)
        assert exc.value.info.hint
    finally:
        await h.close()


async def test_a_wake_is_merged_and_driver_silence_warns_then_pauses(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        for i in range(600, 603):
            await h.tick(i)
        state = (await h.agents.view(agent_id)).record.state
        assert state.wakes == 3
        assert "agent_driver_silent" in h.kinds()
        assert state.status == "running"
        for i in range(603, 606):
            await h.tick(i)
        state = (await h.agents.view(agent_id)).record.state
        assert state.status == "paused"
        assert state.pause_reason == "driver_silent"
    finally:
        await h.close()


async def test_a_three_hour_sleep_replays_nothing_and_logs_one_gap(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200", silent_pause=False))
        agent_id = view.record.config.agent_id
        await h.tick(600)
        wakes_before = (await h.agents.view(agent_id)).record.state.wakes
        h.clock.now += 3 * HOUR
        await h.tick(index_at(h.clock.now))
        state = (await h.agents.view(agent_id)).record.state
        assert state.status == "running"
        # One wake for the newest candle, no replay of the ~180 missed ones, one gap event.
        assert state.wakes == wakes_before + 1
        assert h.kinds().count("gap") == 1
    finally:
        await h.close()


async def test_a_crash_while_starting_leaves_no_reservation(tmp_path: Path) -> None:
    h = await build(tmp_path, fail_on=2)
    try:
        with pytest.raises(OSError):
            await h.agents.start(request("200"))
        # The crash left a starting row; recovery settles it and returns the funds.
        await h.agents.recover()
        views = await h.agents.sessions(10)
        assert [v.record.state.status for v in views] in ([], ["stopped"], ["failed"])
        assert h.spot("USDT") == D("1000")
    finally:
        await h.close()


async def test_recovery_reattaches_a_running_session(tmp_path: Path) -> None:
    h = await build(tmp_path)
    view = await h.agents.start(request("200"))
    agent_id = view.record.config.agent_id
    await h.close()
    again = await build(tmp_path)
    try:
        await again.agents.recover()
        state = (await again.agents.view(agent_id)).record.state
        assert state.status in {"running", "paused"}
        assert again.spot("USDT") == D("800")
    finally:
        await again.close()


async def test_the_session_briefing_matches_get_agent(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        view = await h.agents.start(request("200"))
        agent_id = view.record.config.agent_id
        facts = await h.agents.facts(agent_id)
        assert facts.agent_id == agent_id
        assert facts.status == "running"
        assert facts.cash == D("200")
        assert facts.equity == view.equity
    finally:
        await h.close()


def test_candle_grid_constants_are_consistent() -> None:
    assert NOW > BASE + STEP


async def test_a_price_alert_on_a_session_symbol_wakes_it(tmp_path: Path) -> None:
    import asyncio

    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.tick(600)
        await h.agents.log_decision(
            aid, check_decision("hold", "waiting", None, None, None, None, None)
        )
        before = h.kinds().count("agent_wake")
        h.agents.on_price_alert(SYMBOL, h.clock.now)
        for _ in range(5):
            await asyncio.sleep(0)
        assert h.kinds().count("agent_wake") == before + 1
        assert (await h.agents.view(aid)).record.state.pending == "event"
    finally:
        await h.close()


async def test_an_admin_loosen_is_journaled_as_an_adjustment(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.agents.loosen(aid, {"max_order_pct": "50"})
        rows = await h.agents.decisions(aid, 10, 0)
        assert [(r.trigger, r.action, r.driver) for r in rows] == [("manual", "adjust", "person")]
    finally:
        await h.close()
