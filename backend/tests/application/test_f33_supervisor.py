"""F33 supervisor sessions: qualification (AC1), child funding and money (AC2), scoping and refusals
(AC3), the limits at their boundaries and the loss rules (AC4), wake-ups and links (AC5), crash
safety (AC6) and recovery. Scripted strategies, fake clock, fake candles."""

from decimal import Decimal
from pathlib import Path

import pytest

from application.f31_support import NOW, SYMBOL
from application.f33_support import (
    MEAN,
    TREND,
    build_supervised,
    buy_all_at,
    code_of,
    supervise_request,
    trend_allowed,
)
from papertrading.application.agents import AllowRequest
from papertrading.application.live_control import StartRequest
from papertrading.application.supervisor import ChildRequest
from papertrading.domain.agent.limits import ParamRange
from papertrading.domain.agent.session import PauseReason, Status
from papertrading.domain.errors import DomainError

D = Decimal
HOUR = 3_600_000
TREND_CODE = code_of(TREND, 2)
MEAN_CODE = code_of(MEAN, 1)


def child_req(**overrides: object) -> ChildRequest:
    values: dict[str, object] = {
        "strategy": TREND,
        "version": 2,
        "quote": D(100),
        "params": {"fast": 10},
    }
    values.update(overrides)
    return ChildRequest(**values)  # pyright: ignore[reportArgumentType]


def limit_of(exc: DomainError) -> str:
    return str(exc.info.details["limit"])


async def supervisor(tmp_path: Path, qualified: bool = True, **kwargs: object):  # type: ignore[no-untyped-def]
    s = await build_supervised(tmp_path, **kwargs)  # pyright: ignore[reportArgumentType]
    if qualified:
        s.registry.add(TREND, 2, "R-trend")
        s.registry.add(MEAN, 1, "R-mean")
    view = await s.agents.start(supervise_request(quote="300"))
    return s, view.record.config.agent_id


# AC1 qualification


async def test_a_version_without_a_backtest_is_refused_with_a_hint(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path)
    try:
        with pytest.raises(DomainError) as info:
            await s.agents.start(supervise_request())
        assert info.value.info.code == "strategy_not_qualified"
        assert info.value.info.hint
        assert s.spot("USDT") == D("1000")
    finally:
        await s.close()


async def test_guard_warnings_and_an_unchecked_holdout_refuse_a_version(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path, holdout_pct=20.0)
    try:
        s.registry.add(TREND, 2, "R-warn", warnings=1)
        with pytest.raises(DomainError) as info:
            await s.agents.start(supervise_request())
        assert info.value.info.code == "strategy_not_qualified"
        s.registry.add(TREND, 2, "R-unchecked", hold="unchecked")
        with pytest.raises(DomainError):
            await s.agents.start(supervise_request())
        s.registry.add(TREND, 2, "R-good", hold="checked")
        view = await s.agents.start(supervise_request())
        allowed = view.record.config.allowed[0]
        assert allowed.ref() == "trend@2"
        assert "code" not in allowed.summary
    finally:
        await s.close()


# AC2 funding and money


async def test_a_child_is_funded_from_the_session_and_the_money_nets_to_zero(
    tmp_path: Path,
) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        wallet = f"agent:{agent}"
        child = await s.supervisor.start_child(agent, child_req())
        run_id = child.record.config.run_id
        assert s.spot("USDT") == D("700")
        assert s.wallet_of(wallet, "USDT") == D("200")
        assert s.wallet_of(run_id, "USDT") == D("100")
        assert s.ledger_net(wallet, "USDT") == D("200")
        assert s.ledger_net(f"live:{run_id}", "USDT") == D("100")
        view = await s.agents.view(agent)
        assert view.record.state.children == (run_id,)
        await s.agents.stop(agent, close=True)
        assert s.spot("USDT") == D("1000")
        assert s.ledger_net(wallet, "USDT") == D("0")
        assert s.ledger_net(f"live:{run_id}", "USDT") == D("0")
    finally:
        await s.close()


async def test_a_child_that_bought_is_sold_on_close_and_the_ledgers_reconcile(
    tmp_path: Path,
) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        child = await s.supervisor.start_child(agent, child_req())
        run_id = child.record.config.run_id
        await s.tick(600)
        assert s.ledger_net(f"live:{run_id}", "BTC") == D("1")
        await s.agents.stop(agent, close=True)
        assert s.spot("BTC") == D("0")
        assert s.ledger_net(f"agent:{agent}", "USDT") == D("0")
        assert s.ledger_net(f"live:{run_id}", "USDT") == D("0")
        assert s.ledger_net(f"live:{run_id}", "BTC") == D("0")
    finally:
        await s.close()


# AC3 scoping and refusals


async def test_each_refusal_names_its_limit(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        cases = [
            (child_req(strategy=MEAN, version=1), "strategy"),
            (child_req(params={"fast": 25}), "params"),
            (child_req(params={"slow": 3}), "params"),
            (child_req(symbol="ETHUSDT"), "symbols"),
            (child_req(quote=D("300.01")), "free_balance"),
        ]
        for request, limit in cases:
            with pytest.raises(DomainError) as info:
                await s.supervisor.start_child(agent, request)
            assert info.value.info.code == "agent_limit"
            assert limit_of(info.value) == limit
            assert info.value.info.hint
    finally:
        await s.close()


async def test_base_funding_is_refused_by_the_live_run_too(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        with pytest.raises(DomainError) as info:
            await s.live.start(
                StartRequest(
                    symbol=SYMBOL,
                    timeframe="1m",
                    quote=D(10),
                    code=TREND_CODE,
                    base=D("0.5"),
                    parent_agent_id=agent,
                )
            )
        assert info.value.info.location == "base"
        assert s.spot("USDT") == D("700")
    finally:
        await s.close()


async def test_a_session_stops_only_its_own_children(tmp_path: Path) -> None:
    s, first = await supervisor(tmp_path)
    try:
        second_view = await s.agents.start(supervise_request(quote="300"))
        second = second_view.record.config.agent_id
        child = await s.supervisor.start_child(first, child_req())
        run_id = child.record.config.run_id
        s.clock.now = NOW + 5 * HOUR
        with pytest.raises(DomainError) as info:
            await s.supervisor.stop_child(second, run_id, close=False)
        assert limit_of(info.value) == "scope"
        person = await s.live.start(
            StartRequest(symbol=SYMBOL, timeframe="1m", quote=D(10), code=TREND_CODE)
        )
        with pytest.raises(DomainError) as info:
            await s.supervisor.stop_child(first, person.record.config.run_id, close=False)
        assert limit_of(info.value) == "scope"
        assert (await s.live.view(run_id)).record.state.status == "running"
    finally:
        await s.close()


async def test_a_refused_action_is_journaled_with_its_limit(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        with pytest.raises(DomainError):
            await s.supervisor.start_child(agent, child_req(params={"fast": 99}))
        rows = s.store.decisions(agent, 5, 0)
        assert any(entry.get("limit") == "params" for row in rows for entry in row.refusals)
    finally:
        await s.close()


# AC4 limits at the boundary and the loss rules


async def test_min_run_hours_holds_a_child_back_until_the_mark(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        child = await s.supervisor.start_child(agent, child_req())
        run_id = child.record.config.run_id
        s.clock.now = NOW + 4 * HOUR - 1_000
        with pytest.raises(DomainError) as info:
            await s.supervisor.stop_child(agent, run_id, close=False)
        assert limit_of(info.value) == "min_run_hours"
        s.clock.now = NOW + 4 * HOUR
        result = await s.supervisor.stop_child(agent, run_id, close=False)
        assert result.view.record.state.status == "stopped"
    finally:
        await s.close()


async def test_the_person_can_stop_a_child_at_any_time(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        child = await s.supervisor.start_child(agent, child_req())
        result = await s.live.stop(child.record.config.run_id, close=False)
        assert result.view.record.state.status == "stopped"
    finally:
        await s.close()


async def test_max_children_is_a_running_count(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        await s.supervisor.start_child(agent, child_req(quote=D(10)))
        await s.supervisor.start_child(agent, child_req(quote=D(10)))
        with pytest.raises(DomainError) as info:
            await s.supervisor.start_child(agent, child_req(quote=D(10)))
        assert limit_of(info.value) == "max_children"
    finally:
        await s.close()


async def test_max_starts_per_day_is_rolling(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path)
    try:
        s.registry.add(TREND, 2, "R-trend")
        view = await s.agents.start(supervise_request(quote="300", max_children=5))
        agent = view.record.config.agent_id
        for _ in range(4):
            await s.supervisor.start_child(agent, child_req(quote=D(10)))
        with pytest.raises(DomainError) as info:
            await s.supervisor.start_child(agent, child_req(quote=D(10)))
        assert limit_of(info.value) == "max_starts_per_day"
        s.clock.now = NOW + 25 * HOUR
        await s.supervisor.start_child(agent, child_req(quote=D(10)))
    finally:
        await s.close()


async def test_a_daily_loss_pauses_the_session_and_the_children_run_on(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        child = await s.supervisor.start_child(agent, child_req())
        run_id = child.record.config.run_id
        await s.tick(600)
        await s.tick(601, ask="80", bid="79.9")
        view = await s.agents.view(agent)
        assert view.record.state.status == Status.PAUSED
        assert view.record.state.pause_reason == PauseReason.DAILY_LOSS
        assert (await s.live.view(run_id)).record.state.status == "running"
    finally:
        await s.close()


async def test_a_total_loss_stops_every_child_with_close_and_pauses(tmp_path: Path) -> None:
    s, agent = await supervisor(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    try:
        child = await s.supervisor.start_child(agent, child_req())
        run_id = child.record.config.run_id
        await s.tick(600)
        await s.tick(601, ask="20", bid="19.9")
        view = await s.agents.view(agent)
        assert view.record.state.status == Status.PAUSED
        assert view.record.state.pause_reason == PauseReason.TOTAL_LOSS
        stopped = (await s.live.view(run_id)).record.state
        assert stopped.status == "stopped"
        assert stopped.stop_reason == "stopped with the supervisor"
        assert s.ledger_net(f"live:{run_id}", "BTC") == D("0")
    finally:
        await s.close()


# AC5 wake-ups and links


async def test_a_child_stop_wakes_the_session_once_and_links_to_the_decision(
    tmp_path: Path,
) -> None:
    s, agent = await supervisor(tmp_path)
    try:
        child = await s.supervisor.start_child(agent, child_req())
        run_id = child.record.config.run_id
        s.clock.now = NOW + 4 * HOUR
        await s.supervisor.stop_child(agent, run_id, close=False)
        view = await s.agents.view(agent)
        assert view.record.state.pending == "event"
        data = s.agents.decision_input(
            "stop", "The child stopped.", None, None, None, None, None, "supervise"
        )
        record = await s.agents.log_decision(agent, data)
        assert record.children == (run_id,)
        after = await s.agents.view(agent)
        assert after.record.state.children == ()
        assert after.record.state.pending is None
    finally:
        await s.close()


async def test_the_session_keeps_its_children_across_a_restart(tmp_path: Path) -> None:
    first = await supervisor(tmp_path)
    s1, agent = first
    child = await s1.supervisor.start_child(agent, child_req())
    run_id = child.record.config.run_id
    s2 = await build_supervised(tmp_path)
    try:
        await s2.agents.recover()
        await s2.live.recover()
        assert agent in [r.config.agent_id for r in s2.store.live()]
        assert run_id in s2.live.running_ids
        record = (await s2.live.view(run_id)).record
        assert record.config.parent_agent_id == agent
        assert s2.wallet_of(f"agent:{agent}", "USDT") == D("200")
    finally:
        await s2.close()
        await s1.close()


# AC6 crash safety


async def test_a_crash_while_linking_a_child_leaves_no_half_state(tmp_path: Path) -> None:
    # Agent saves: create (1), start (2), then the child's link (3), which is made to fail.
    s, agent = await supervisor(tmp_path, fail_on=3)
    try:
        with pytest.raises(OSError):
            await s.supervisor.start_child(agent, child_req())
        assert s.live.running_ids == []
        assert s.live.running_children(agent) == 0
        assert s.wallet_of(f"agent:{agent}", "USDT") == D("300")
        assert s.spot("USDT") == D("700")
        view = await s.agents.view(agent)
        assert view.record.state.children == ()
        assert s.ledger_net(f"agent:{agent}", "USDT") == D("300")
        children = await s.live.children(agent)
        assert [c.record.state.status for c in children] == ["failed"]
    finally:
        await s.close()


# Qualification helpers used by the scripts above


async def test_a_mean_reverter_with_no_range_takes_the_saved_defaults(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path)
    try:
        s.registry.add(MEAN, 1, "R-mean")
        view = await s.agents.start(
            supervise_request(
                allowed=[AllowRequest(name=MEAN, version=1, ranges={})],
            )
        )
        entry = view.record.config.allowed[0]
        assert entry.ranges == {}
        assert entry.ref() == "mean@1"
        assert trend_allowed() == AllowRequest(
            name=TREND, version=2, ranges={"fast": ParamRange(low=D(5), high=D(20))}
        )
    finally:
        await s.close()
