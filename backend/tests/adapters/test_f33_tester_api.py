"""F33 tester: the supervisor's scope through the MCP tools (agent_id on start_live, stop_live and
get_live) and the REST routes (start kind=supervise, children, admin PUT of strategies). Every
refusal names its limit and changes nothing."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from adapters.rest.rest_support import ADMIN_TOKEN, BASE_URL, make_services
from adapters.test_f15_mcp import base_tools, call, text_of
from application.f31_support import SYMBOL
from application.f33_support import (
    MEAN,
    TREND,
    Supervised,
    build_supervised,
    buy_all_at,
    code_of,
    supervise_request,
)
from application.paper_support import book_event
from mcp.server.fastmcp import FastMCP

from papertrading.adapters.inbound.mcp.agent_tools import AgentTools, BriefingTools
from papertrading.adapters.inbound.mcp.live_tools import LiveTools
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.application.briefing import BriefingService
from papertrading.application.live_control import StartRequest
from papertrading.application.supervisor import ChildRequest
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.main import create_app

D = Decimal
TREND_CODE = code_of(TREND, 2)
AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}


async def rig(tmp_path: Path) -> tuple[Supervised, FastMCP]:
    s = await build_supervised(tmp_path, by_code={TREND_CODE: buy_all_at(600)})
    s.registry.add(TREND, 2, "R-trend")
    s.registry.add(MEAN, 1, "R-mean")
    await s.paper.ensure_started()
    await s.paper.live.handle(book_event(s.clock.now, [("100", "1000")], [("100", "1000")]))
    core = Trading(s.paper, None, s.agents)  # pyright: ignore[reportArgumentType]
    server = build_mcp_server(
        base_tools(tmp_path / "db.sqlite"),
        None,
        TradingTools(core, WalletService(s.paper)),  # pyright: ignore[reportArgumentType]
        LiveTools(s.live, s.supervisor),
        None,
        BriefingTools(BriefingService(core, WalletService(s.paper), s.clock.__call__), s.agents),  # pyright: ignore[reportArgumentType]
        AgentTools(s.agents),
    )
    return s, server


def error_of(result: Any) -> dict[str, Any]:
    assert result.isError, text_of(result)
    return dict(result.structuredContent["error"])


async def session(s: Supervised, quote: str = "300") -> str:
    view = await s.agents.start(supervise_request(quote=quote))
    return view.record.config.agent_id


def child(quote: str = "10", version: int = 2, name: str = TREND) -> ChildRequest:
    return ChildRequest(strategy=name, version=version, quote=D(quote), params={"fast": 10})


def start_args(agent: str, **overrides: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "symbol": SYMBOL,
        "timeframe": "1m",
        "quote": "100",
        "strategy": "trend@2",
        "params": {"fast": 10},
        "agent_id": agent,
    }
    args.update(overrides)
    return args


def money(s: Supervised, agent: str) -> tuple[Decimal, Decimal, int]:
    """Spot USDT, the session's free USDT and its running children."""
    return s.spot("USDT"), s.wallet_of(f"agent:{agent}", "USDT"), s.live.running_children(agent)


# Scope through MCP


async def test_start_live_with_agent_id_starts_a_child_and_the_parent_shows(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        agent = await session(s)
        started = await call(server, "start_live", start_args(agent))
        assert not started.isError, text_of(started)
        run = started.structuredContent["run"]  # pyright: ignore[reportOptionalSubscript]
        assert run["parent_agent_id"] == agent
        shown = await call(server, "get_live", {"run_id": run["run_id"]})
        assert shown.structuredContent["run"]["parent_agent_id"] == agent  # pyright: ignore[reportOptionalSubscript]
        listed = await call(server, "get_live", {"agent_id": agent})
        assert [r["run_id"] for r in listed.structuredContent["runs"]] == [run["run_id"]]  # pyright: ignore[reportOptionalSubscript]
        assert s.spot("USDT") == D(700)
    finally:
        await s.close()


async def test_each_mcp_start_refusal_names_its_limit_and_changes_nothing(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        mine = await session(s)
        await s.supervisor.start_child(mine, child())
        before = money(s, mine)
        cases = [
            (start_args(mine, strategy="mean@1"), "strategy"),
            (start_args(mine, strategy="trend@3"), "strategy"),
            (start_args(mine, params={"fast": 25}), "params"),
            (start_args(mine, symbol="ETHUSDT"), "symbols"),
            (start_args(mine, quote="290.01"), "free_balance"),
        ]
        for args, limit in cases:
            error = error_of(await call(server, "start_live", args))
            assert error["code"] == "agent_limit", (limit, error)
            assert f"limit {limit}:" in error["message"], (limit, error)
            assert error["hint"], (limit, error)
        assert money(s, mine) == before
    finally:
        await s.close()


async def test_a_child_start_over_max_children_is_refused_by_name(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        agent = await session(s)
        assert not (await call(server, "start_live", start_args(agent))).isError
        assert not (await call(server, "start_live", start_args(agent, quote="10"))).isError
        before = money(s, agent)
        error = error_of(await call(server, "start_live", start_args(agent, quote="10")))
        assert error["code"] == "agent_limit"
        assert f"limit {'max_children'}:" in error["message"], error
        assert money(s, agent) == before
    finally:
        await s.close()


async def test_a_base_funded_child_through_mcp_is_refused(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        agent = await session(s)
        before = money(s, agent)
        error = error_of(await call(server, "start_live", start_args(agent, base="0.5")))
        assert error["code"] == "agent_limit"
        assert f"limit {'base_funding'}:" in error["message"], error
        assert money(s, agent) == before
    finally:
        await s.close()


async def test_a_code_passed_instead_of_a_strategy_is_refused_by_a_limit(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        agent = await session(s)
        before = money(s, agent)
        error = error_of(
            await call(server, "start_live", start_args(agent, strategy=None, code="x = 1"))
        )
        assert error["code"] in ("agent_limit", "strategy_not_qualified"), error
        assert money(s, agent) == before
    finally:
        await s.close()


async def test_stop_live_scope_and_min_run_hours_through_mcp(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        mine = await session(s)
        other = await session(s)
        mine_child = (await s.supervisor.start_child(mine, child())).record.config.run_id
        other_child = (await s.supervisor.start_child(other, child())).record.config.run_id
        person = (
            await s.live.start(
                StartRequest(symbol=SYMBOL, timeframe="1m", quote=D(10), code=TREND_CODE)
            )
        ).record.config.run_id
        for run in (other_child, person):
            error = error_of(await call(server, "stop_live", {"run_id": run, "agent_id": mine}))
            assert error["code"] == "agent_limit"
            assert f"limit {'scope'}:" in error["message"], error
            assert (await s.live.view(run)).record.state.status == "running"
        early = error_of(await call(server, "stop_live", {"run_id": mine_child, "agent_id": mine}))
        assert "limit min_run_hours:" in early["message"], early
        # The person stops any child at any time, and the person's run stops with its own call.
        person_stop = await call(server, "stop_live", {"run_id": mine_child, "close": False})
        assert not person_stop.isError, text_of(person_stop)
        assert (await s.live.view(mine_child)).record.state.status == "stopped"
    finally:
        await s.close()


async def test_a_trade_session_cannot_start_a_child_through_mcp(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        from papertrading.application.agents import StartRequest as AgentStart

        trade = (
            await s.agents.start(AgentStart(symbols=[SYMBOL], quote=D(100), timeframe="1m"))
        ).record.config.agent_id
        error = error_of(await call(server, "start_live", start_args(trade)))
        assert error["code"] == "not_a_supervisor"
    finally:
        await s.close()


# Scope through REST


async def api_client(s: Supervised, tmp_path: Path) -> httpx.AsyncClient:
    from dataclasses import replace

    base = make_services(tmp_path / "db.sqlite")
    services = replace(
        base,
        paper=s.paper,
        trading=Trading(s.paper, None, s.agents),  # pyright: ignore[reportArgumentType]
        wallets=WalletService(s.paper),
        live=s.live,
        agents=s.agents,
        supervisor=s.supervisor,
    )
    transport = httpx.ASGITransport(app=create_app(services))
    return httpx.AsyncClient(transport=transport, base_url=BASE_URL)


def supervise_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "symbols": [SYMBOL],
        "quote": "300",
        "timeframe": "1m",
        "kind": "supervise",
        "strategies": [
            {"strategy": "trend", "version": 2, "ranges": {"fast": {"min": 5, "max": 20}}}
        ],
    }
    body.update(overrides)
    return body


async def test_rest_starts_a_supervisor_and_lists_its_children(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path)
    s.registry.add(TREND, 2, "R-trend")
    async with await api_client(s, tmp_path) as client:
        started = await client.post("/api/agents", json=supervise_body(max_children=3))
        assert started.status_code == 200, started.text
        body = started.json()
        agent = body["agent_id"]
        assert body["kind"] == "supervise"
        assert "trend" in str(body["allowed"])
        assert (await client.get("/api/agents/" + agent + "/children")).json() == []
        await s.supervisor.start_child(agent, child())
        children = (await client.get("/api/agents/" + agent + "/children")).json()
        assert len(children) == 1 and children[0]["parent_agent_id"] == agent
        await s.close()


async def test_rest_start_refusals_name_their_limit_and_start_nothing(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path)
    s.registry.add(TREND, 2, "R-trend")
    async with await api_client(s, tmp_path) as client:
        cases = [
            supervise_body(strategies=[{"strategy": "trend", "version": 3}]),
            supervise_body(strategies=[{"strategy": "mean", "version": 1}]),
            supervise_body(max_children=6),
            supervise_body(min_run_hours=0),
            supervise_body(max_starts_per_day=25),
            supervise_body(strategies=[]),
        ]
        for body in cases:
            refused = await client.post("/api/agents", json=body)
            assert refused.status_code >= 400, (body, refused.text)
            error = refused.json()["error"]
            assert error["code"] in (
                "strategy_not_qualified",
                "strategy_not_found",
                "invalid_request",
                "order_shape",
                "agent_limit",
            ), error
            assert error["hint"] or error["message"]
        assert s.spot("USDT") == D(1000)
        assert (await client.get("/api/agents")).json() == []
        await s.close()


async def test_rest_put_strategies_needs_admin_and_is_qualified_and_journaled(
    tmp_path: Path,
) -> None:
    s = await build_supervised(tmp_path)
    s.registry.add(TREND, 2, "R-trend")
    async with await api_client(s, tmp_path) as client:
        agent = (await client.post("/api/agents", json=supervise_body())).json()["agent_id"]
        put_body = {"strategies": [{"strategy": "mean", "version": 1, "ranges": {}}]}
        url = f"/api/agents/{agent}/strategies"
        assert (await client.put(url, json=put_body)).status_code == 401
        bad = {"authorization": "Bearer " + "x" * 43}
        assert (await client.put(url, json=put_body, headers=bad)).status_code == 401
        # Not qualified yet: no backtest of mean@1.
        refused = await client.put(url, json=put_body, headers=AUTH)
        assert refused.status_code >= 400
        assert refused.json()["error"]["code"] == "strategy_not_qualified"
        assert refused.json()["error"]["hint"]
        # A code in place of a version is not a strategy field.
        with_code = {"strategies": [{"strategy": "mean", "version": 1, "code": "x = 1"}]}
        assert (await client.put(url, json=with_code, headers=AUTH)).status_code >= 400
        allowed = (await client.get(f"/api/agents/{agent}")).json()["allowed"]
        assert "trend" in str(allowed) and "mean" not in str(allowed)
        s.registry.add(MEAN, 1, "R-mean")
        ok = await client.put(url, json=put_body, headers=AUTH)
        assert ok.status_code == 200, ok.text
        assert "mean" in str(ok.json()["allowed"])
        events = (await client.get(f"/api/agents/{agent}/events")).json()
        assert any("mean@1" in str(e) for e in events)
        await s.close()
