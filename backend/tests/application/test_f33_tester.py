"""F33 tester: money reconciliation (check 1), the min_run_hours boundary and the child's own
risk stop (3), the loss rules (4), the rolling start count (5), crash points (6) and the
qualification and journaling of allowed strategies (7). Scripted strategies, fake clock, fake
candles; no model server."""

import asyncio
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from application.f31_support import NOW, SYMBOL
from application.f33_support import (
    MEAN,
    TREND,
    Supervised,
    build_supervised,
    buy_all_at,
    code_of,
    supervise_request,
)
from application.paper_support import book_event, trade
from papertrading.application.agents import AllowRequest
from papertrading.application.agents import StartRequest as AgentStart
from papertrading.application.live_control import StartRequest
from papertrading.application.supervisor import ChildRequest
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.domain.agent.session import PauseReason, Status
from papertrading.domain.errors import DomainError
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import OrderRequest, OrderType, Side

D = Decimal
HOUR = 3_600_000
DAY = 86_400_000
TREND_CODE = code_of(TREND, 2)


def child_req(**overrides: object) -> ChildRequest:
    values: dict[str, object] = {
        "strategy": TREND,
        "version": 2,
        "quote": D(100),
        "params": {"fast": 10},
    }
    values.update(overrides)
    return ChildRequest(**values)  # pyright: ignore[reportArgumentType]


async def settle(s: Supervised, run_id: str) -> None:
    """Let the risk stop task of a trade price finish."""
    for _ in range(300):
        if (await s.live.view(run_id)).record.state.status != "running":
            return
        await asyncio.sleep(0.005)


def limit_of(exc: DomainError) -> str:
    return str(exc.info.details["limit"])


async def open_book(s: Supervised, ask: str = "100") -> None:
    await s.paper.ensure_started()
    await s.paper.live.handle(book_event(s.clock.now, [(ask, "1000")], [(ask, "1000")]))


async def supervisor(tmp_path: Path, **kwargs: object) -> tuple[Supervised, str]:
    s = await build_supervised(tmp_path, **kwargs)  # pyright: ignore[reportArgumentType]
    s.registry.add(TREND, 2, "R-trend")
    s.registry.add(MEAN, 1, "R-mean")
    view = await s.agents.start(supervise_request(quote="300"))
    return s, view.record.config.agent_id


def assert_reconciles(s: Supervised, owner: str, assets: tuple[str, ...] = ("USDT", "BTC")) -> None:
    """A session's ledger key is agent:<id> and its wallet is the same; a run's is live:<id>."""
    ledger = f"live:{owner}" if owner.startswith("L-") else f"agent:{owner}"
    holder = owner if owner.startswith("L-") else f"agent:{owner}"
    for asset in assets:
        assert s.ledger_net(ledger, asset) == s.wallet_of(holder, asset), (owner, asset)


# Check 1: money


async def test_money_reconciles_across_children_a_person_run_a_spot_trade_and_a_trade_session(
    tmp_path: Path,
) -> None:
    s = await build_supervised(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        s.registry.add(TREND, 2, "R-trend")
        await open_book(s)
        person = (
            await s.live.start(
                StartRequest(symbol=SYMBOL, timeframe="1m", quote=D(100), code=TREND_CODE)
            )
        ).record.config.run_id
        await Trading(s.paper, None, s.agents).place(  # pyright: ignore[reportArgumentType]
            PlaceArgs(symbol=SYMBOL, side=Side.BUY, type=OrderType.MARKET, quantity=D("0.5"))
        )
        assert s.spot("USDT") == D(850) and s.spot("BTC") == D("0.5")
        agent = (await s.agents.start(supervise_request(quote="300"))).record.config.agent_id
        c1 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        c2 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        trade = (
            await s.agents.start(AgentStart(symbols=[SYMBOL], quote=D(100), timeframe="1m"))
        ).record.config.agent_id
        # Session starts: 300 + 100 (person run was 100 before) and the trade session's 100.
        assert s.spot("USDT") == D(450) and s.spot("BTC") == D("0.5")
        await s.tick(600, ask="100", bid="100")
        await s.agents.place(
            trade,
            OrderRequest(
                symbol=SYMBOL, side=Side.BUY, type=OrderType.MARKET, quote_order_qty=D(20)
            ),
        )
        # Fills happened in every sub-wallet, and spot did not move.
        assert s.spot("USDT") == D(450) and s.spot("BTC") == D("0.5")
        assert s.wallet_of(c1, "BTC") == D(1) and s.wallet_of(c2, "BTC") == D(1)
        assert s.wallet_of(person, "BTC") == D(1)
        assert s.wallet_of(f"agent:{agent}", "USDT") == D(100)
        assert s.wallet_of(f"agent:{trade}", "USDT") == D(80)
        assert s.wallet_of(f"agent:{trade}", "BTC") == D("0.2")
        for owner in (agent, trade, person, c1, c2):
            assert_reconciles(s, owner)
        await s.tick(601, ask="110", bid="110")
        await s.live.stop(person, close=True)
        assert s.spot("USDT") == D(560) and s.spot("BTC") == D("0.5")
        await s.agents.stop(agent, close=True)
        assert s.spot("USDT") == D(880)
        await s.agents.stop(trade, close=True)
        # 1000 - 50 (manual buy) + 32 P&L (person 10, children 10 each, trade session 2)
        assert s.spot("USDT") == D(982)
        assert s.spot("BTC") == D("0.5")
        for key in (
            f"agent:{agent}",
            f"agent:{trade}",
            f"live:{person}",
            f"live:{c1}",
            f"live:{c2}",
        ):
            assert s.ledger_net(key, "USDT") == D(0), key
            assert s.ledger_net(key, "BTC") == D(0), key
    finally:
        await s.close()


async def test_close_false_returns_the_base_of_children_to_spot(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        await open_book(s)
        child = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        await s.tick(600, ask="100", bid="100")
        assert s.wallet_of(child, "BTC") == D(1)
        s.clock.now = NOW + 4 * HOUR
        await s.supervisor.stop_child(agent, child, close=False)
        # The base stays in the child's ledger wallet and comes back into the session.
        assert s.wallet_of(f"agent:{agent}", "BTC") == D(1)
        assert s.wallet_of(f"agent:{agent}", "USDT") == D(200)
        assert s.spot("BTC") == D(0)
        await s.agents.stop(agent, close=False)
        assert s.spot("BTC") == D(1)
        assert s.spot("USDT") == D(900)
        assert s.ledger_net(f"agent:{agent}", "BTC") == D(0)
        assert s.ledger_net(f"agent:{agent}", "USDT") == D(0)
        assert s.ledger_net(f"live:{child}", "BTC") == D(0)
    finally:
        await s.close()


# Check 3: min_run_hours boundary, person stop, child risk stop


async def test_a_child_risk_stop_fires_at_age_zero_and_wakes_the_session_once(
    tmp_path: Path,
) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        await open_book(s)
        child = (
            await s.supervisor.start_child(agent, child_req(stops=RiskStops(stop_below=D("95"))))
        ).record.config.run_id
        await s.tick(600, ask="90", bid="90")
        await s.paper.live.handle(trade(s.clock.now, "90", "1"))
        await settle(s, child)
        stopped = (await s.live.view(child)).record.state
        assert stopped.status == "stopped"
        assert stopped.stop_reason is not None and stopped.stop_reason.startswith("risk_stop")
        view = await s.agents.view(agent)
        assert "event" in (view.record.state.pending or "")
        events = await s.agents.events(agent)
        kinds = [e.kind for e in events]
        assert kinds.count("child_stop") == 1
        assert kinds.count("child_start") == 1
        assert kinds.count("wake") == 1
    finally:
        await s.close()


async def test_person_stop_of_a_child_works_at_any_age(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        child = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        result = await s.live.stop(child, close=False)
        assert result.view.record.state.status == "stopped"
    finally:
        await s.close()


async def test_min_run_hours_refuses_one_second_early_and_allows_at_the_mark(
    tmp_path: Path,
) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        child = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        s.clock.now = NOW + 4 * HOUR - 1_000
        with pytest.raises(DomainError) as info:
            await s.supervisor.stop_child(agent, child, close=False)
        assert info.value.info.code == "agent_limit"
        assert limit_of(info.value) == "min_run_hours"
        assert info.value.info.hint
        assert (await s.live.view(child)).record.state.status == "running"
        s.clock.now = NOW + 4 * HOUR
        result = await s.supervisor.stop_child(agent, child, close=False)
        assert result.view.record.state.status == "stopped"
    finally:
        await s.close()


# Check 4: loss rules


async def test_daily_loss_pauses_with_both_children_running(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        await open_book(s)
        c1 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        c2 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        await s.tick(600, ask="100", bid="100")
        await s.tick(601, ask="80", bid="80")  # equity 100 + 2 x 80 = 260, below 285 (-5%)
        view = await s.agents.view(agent)
        assert view.record.state.status == Status.PAUSED
        assert view.record.state.pause_reason == PauseReason.DAILY_LOSS
        assert (await s.live.view(c1)).record.state.status == "running"
        assert (await s.live.view(c2)).record.state.status == "running"
    finally:
        await s.close()


async def test_total_loss_stops_every_child_with_close_once(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        await open_book(s)
        c1 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        c2 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        await s.tick(600, ask="100", bid="100")
        await s.tick(601, ask="20", bid="20")  # equity 100 + 2 x 20 = 140, below 240 (-20%)
        view = await s.agents.view(agent)
        assert view.record.state.status == Status.PAUSED
        assert view.record.state.pause_reason == PauseReason.TOTAL_LOSS
        for run in (c1, c2):
            state = (await s.live.view(run)).record.state
            assert state.status == "stopped"
            assert s.ledger_net(f"live:{run}", "BTC") == D(0)
        assert s.wallet_of(f"agent:{agent}", "USDT") == D(140)
        before = [e.kind for e in await s.agents.events(agent)]
        await s.tick(602, ask="20", bid="20")
        await s.tick(603, ask="10", bid="10")
        after = [e.kind for e in await s.agents.events(agent)]
        assert after.count("child_stop") == before.count("child_stop") == 2
        assert after.count("child_stop") == 2
        assert (await s.agents.view(agent)).record.state.status == Status.PAUSED
        assert s.spot("USDT") == D(900) or s.spot("USDT") == D(700)
    finally:
        await s.close()


async def test_a_child_with_no_known_price_does_not_pause_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        await open_book(s)
        child = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        await s.tick(600, ask="100", bid="100")
        # Forget every price the session and its children hold: equity is then unknown.
        monkeypatch.setattr(s.paper.live, "last_price", lambda symbol: None)
        run = s.agents.live_run(agent)
        assert run is not None
        run.state = replace(run.state, prices={})
        assert s.live.children_value(agent, {}) is None
        # The next candle poll supplies a price again; a flat price must not pause the session.
        await s.tick(601, ask="100", bid="100")
        view = await s.agents.view(agent)
        assert view.record.state.status == Status.RUNNING
        assert (await s.live.view(child)).record.state.status == "running"
    finally:
        await s.close()


# Check 5: rolling 24 h starts


async def test_max_starts_per_day_is_a_rolling_24_hours(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path)
    try:
        s.registry.add(TREND, 2, "R-trend")
        view = await s.agents.start(supervise_request(quote="300", max_children=5))
        agent = view.record.config.agent_id
        for _ in range(4):
            await s.supervisor.start_child(agent, child_req(quote=D(10)))
        with pytest.raises(DomainError) as info:
            await s.supervisor.start_child(agent, child_req(quote=D(10)))
        assert info.value.info.code == "agent_limit"
        assert limit_of(info.value) == "max_starts_per_day"
        s.clock.now = NOW + DAY - 1_000
        with pytest.raises(DomainError):
            await s.supervisor.start_child(agent, child_req(quote=D(10)))
        s.clock.now = NOW + DAY + 1_000
        await s.supervisor.start_child(agent, child_req(quote=D(10)))
        assert s.live.running_children(agent) == 5
    finally:
        await s.close()


async def test_a_fifth_start_is_allowed_exactly_24_hours_after_the_first(tmp_path: Path) -> None:
    # Spec: allowed again 24 h after the first start. The first start is at NOW.
    s = await build_supervised(tmp_path)
    try:
        s.registry.add(TREND, 2, "R-trend")
        view = await s.agents.start(supervise_request(quote="300", max_children=5))
        agent = view.record.config.agent_id
        for _ in range(4):
            await s.supervisor.start_child(agent, child_req(quote=D(10)))
        s.clock.now = NOW + DAY
        await s.supervisor.start_child(agent, child_req(quote=D(10)))
    finally:
        await s.close()


# Check 6: crash points


async def test_a_crash_after_a_child_reserves_and_before_its_record_leaves_no_half_state(
    tmp_path: Path,
) -> None:
    # The child's reservation is in the paper book's transaction; the crash takes the child's
    # record (and the in-process cleanup after it) with it, so the process dies there.
    s, agent = await supervisor(tmp_path)
    await open_book(s)

    def crash(change: object) -> None:
        raise OSError("process crashed (test)")

    s.live._store.commit = crash  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(OSError):
        await s.supervisor.start_child(agent, child_req())
    await s.close()
    s2 = await build_supervised(tmp_path)
    try:
        await s2.agents.recover()
        await s2.live.recover()
        assert s2.live.running_ids == []
        assert s2.spot("USDT") == D(700)
        assert s2.wallet_of(f"agent:{agent}", "USDT") == D(300)
        assert s2.ledger_net(f"agent:{agent}", "USDT") == D(300)
        children = await s2.live.children(agent)
        assert [c.record.state.status for c in children] == ["failed"]
        assert (await s2.agents.view(agent)).record.state.children == ()
        for c in children:
            assert s2.ledger_net(f"live:{c.record.config.run_id}", "USDT") == D(0)
    finally:
        await s2.close()


async def _stop_with_second_child_failing(s: Supervised, agent: str, c1: str, c2: str) -> None:
    real_commit = s.live._store.commit

    def fail_second(change: Any) -> None:
        if change.run_id == c2 and change.state.status == "stopped":
            raise OSError("disk full (test)")
        real_commit(change)

    s.live._store.commit = fail_second  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(OSError):
        await s.agents.stop(agent, close=True)
    del s.live._store.commit  # pyright: ignore[reportAttributeAccessIssue]


async def test_a_failed_session_stop_leaves_the_funds_exact_and_a_retry_settles(
    tmp_path: Path,
) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        await open_book(s)
        c1 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        c2 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
        await s.tick(600, ask="100", bid="100")
        await s.tick(601, ask="110", bid="110")
        await _stop_with_second_child_failing(s, agent, c1, c2)
        # The first child is stopped and its funds sit in the session; the second still runs.
        assert (await s.live.view(c1)).record.state.status == "stopped"
        assert (await s.live.view(c2)).record.state.status == "running"
        assert s.spot("USDT") == D(700) and s.spot("BTC") == D(0)
        assert s.ledger_net(f"agent:{agent}", "USDT") == D(210)
        # In this process the session's wallet must agree with its ledger.
        assert s.wallet_of(f"agent:{agent}", "USDT") == D(210)
        first_stops = [e for e in await s.agents.events(agent) if e.kind == "child_stop"]
        assert len(first_stops) == 1 and first_stops[0].detail.startswith(c1)
        await s.agents.stop(agent, close=True)
        assert s.spot("USDT") == D(1020) and s.spot("BTC") == D(0)
        for run in (c1, c2):
            assert s.ledger_net(f"live:{run}", "USDT") == D(0)
            assert s.ledger_net(f"live:{run}", "BTC") == D(0)
        assert s.ledger_net(f"agent:{agent}", "USDT") == D(0)
        stops = [e for e in await s.agents.events(agent) if e.kind == "child_stop"]
        assert sorted(e.detail.split(" ", 1)[0] for e in stops) == sorted([c1, c2])
    finally:
        await s.close()


async def test_a_failed_session_stop_settles_after_a_restart(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    await open_book(s)
    c1 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
    c2 = (await s.supervisor.start_child(agent, child_req())).record.config.run_id
    await s.tick(600, ask="100", bid="100")
    await s.tick(601, ask="110", bid="110")
    await _stop_with_second_child_failing(s, agent, c1, c2)
    await s.close()
    s2 = await build_supervised(tmp_path)
    try:
        await s2.agents.recover()
        await s2.live.recover()
        assert (await s2.live.view(c2)).record.state.status == "running"
        assert s2.wallet_of(f"agent:{agent}", "USDT") == D(210)
        await s2.tick(601, ask="110", bid="110")
        await s2.agents.stop(agent, close=True)
        assert s2.spot("USDT") == D(1020) and s2.spot("BTC") == D(0)
        for run in (c1, c2):
            assert s2.ledger_net(f"live:{run}", "USDT") == D(0)
            assert s2.ledger_net(f"live:{run}", "BTC") == D(0)
        stops = [e for e in await s2.agents.events(agent) if e.kind == "child_stop"]
        assert sorted(e.detail.split(" ", 1)[0] for e in stops) == sorted([c1, c2])
    finally:
        await s2.close()


# Check 7: qualification and the journal of a change


async def test_qualification_refuses_with_hints_and_accepts_the_qualified(
    tmp_path: Path,
) -> None:
    s = await build_supervised(tmp_path, holdout_pct=20.0)
    try:
        with pytest.raises(DomainError) as none_info:
            await s.agents.start(supervise_request())
        assert none_info.value.info.code == "strategy_not_qualified"
        assert none_info.value.info.hint
        s.registry.add(TREND, 2, "R-warn", warnings=1)
        with pytest.raises(DomainError) as warn_info:
            await s.agents.start(supervise_request())
        assert warn_info.value.info.code == "strategy_not_qualified"
        assert warn_info.value.info.hint
        s.registry.add(TREND, 2, "R-unchecked", hold="unchecked")
        with pytest.raises(DomainError) as hold_info:
            await s.agents.start(supervise_request())
        assert hold_info.value.info.code == "strategy_not_qualified"
        assert "holdout" in (hold_info.value.info.hint or "")
        assert s.spot("USDT") == D("1000")
        s.registry.add(TREND, 2, "R-good", hold="checked")
        view = await s.agents.start(supervise_request())
        assert view.record.config.allowed[0].ref() == "trend@2"
        assert "code" not in view.record.config.allowed[0].summary
    finally:
        await s.close()


async def test_a_put_of_strategies_is_qualified_and_journaled(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        s.registry.rows = [r for r in s.registry.rows if r.strategy != MEAN]
        with pytest.raises(DomainError) as info:
            await s.agents.set_allowed(agent, [AllowRequest(name=MEAN, version=1)])
        assert info.value.info.code == "strategy_not_qualified"
        view = await s.agents.view(agent)
        assert [a.ref() for a in view.record.config.allowed] == ["trend@2"]
        s.registry.add(MEAN, 1, "R-mean-2")
        view = await s.agents.set_allowed(agent, [AllowRequest(name=MEAN, version=1)])
        assert [a.ref() for a in view.record.config.allowed] == ["mean@1"]
        events = await s.agents.events(agent)
        assert any("mean@1" in e.detail for e in events)
    finally:
        await s.close()
