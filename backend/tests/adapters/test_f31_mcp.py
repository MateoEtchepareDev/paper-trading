"""F31 MCP tools: start, read, stop and journal an agent session through the tool surface."""

from decimal import Decimal
from pathlib import Path
from typing import Any

from adapters.test_f15_mcp import base_tools, call, text_of
from application.f31_support import SYMBOL, build
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from papertrading.adapters.inbound.mcp.agent_tools import AgentTools, BriefingTools
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.application.briefing import BriefingService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService

D = Decimal
AGENT_TOOLS = {"start_agent", "get_agent", "stop_agent", "log_decision"}


async def server_for(tmp_path: Path) -> tuple[FastMCP, Any]:
    h = await build(tmp_path)
    core = Trading(h.paper, None, h.agents)
    server = build_mcp_server(
        base_tools(tmp_path / "db.sqlite"),
        None,
        TradingTools(core, WalletService(h.paper)),
        None,
        None,
        BriefingTools(BriefingService(core, WalletService(h.paper), h.clock.__call__), h.agents),
        AgentTools(h.agents),
    )
    return server, h


def text(result: Any) -> str:
    return text_of(result)


async def test_the_agent_tools_are_registered(tmp_path: Path) -> None:
    # The total of 27 with every tool group is asserted in test_f15_mcp and test_f17_mcp.
    server, h = await server_for(tmp_path)
    try:
        async with create_connected_server_and_client_session(server) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
        assert AGENT_TOOLS | {"get_briefing"} <= names
    finally:
        await h.close()


async def test_start_get_and_stop_round_trip_with_short_summaries(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        started = await call(
            server,
            "start_agent",
            {"symbols": [SYMBOL], "quote": "200", "timeframe": "1m"},
        )
        assert not started.isError
        agent_id = text(started).split()[0]
        assert agent_id.startswith("A-")

        listed = await call(server, "get_agent", {})
        assert agent_id in text(listed)

        single = await call(server, "get_agent", {"agent_id": agent_id})
        assert not single.isError
        assert len(text(single).splitlines()) < 25

        stopped = await call(server, "stop_agent", {"agent_id": agent_id, "action": "stop"})
        assert not stopped.isError
        assert "stopped" in text(stopped)
        assert h.spot("USDT") == D("1000")
    finally:
        await h.close()


async def test_errors_carry_a_code_and_a_hint(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        result = await call(
            server, "start_agent", {"symbols": [SYMBOL], "quote": "0", "timeframe": "1m"}
        )
        assert result.isError
        body = text(result)
        assert "quote" in body
        assert "hint" in body.lower() or "must" in body.lower()
    finally:
        await h.close()


async def test_log_decision_returns_the_decision_and_its_orders(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        started = await call(server, "start_agent", {"symbols": [SYMBOL], "quote": "200"})
        agent_id = text(started).split()[0]
        logged = await call(
            server,
            "log_decision",
            {"agent_id": agent_id, "action": "hold", "reasoning": "waiting for a trend"},
        )
        assert not logged.isError
        assert "logged decision" in text(logged)
        assert "hold" in text(logged)
    finally:
        await h.close()


async def test_an_over_long_reasoning_is_refused_with_a_hint(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        started = await call(server, "start_agent", {"symbols": [SYMBOL], "quote": "200"})
        agent_id = text(started).split()[0]
        result = await call(
            server,
            "log_decision",
            {"agent_id": agent_id, "action": "hold", "reasoning": "r" * 601},
        )
        assert result.isError
        assert "600" in text(result)
    finally:
        await h.close()


async def test_the_session_briefing_has_the_limits_line_and_matches_get_agent(
    tmp_path: Path,
) -> None:
    server, h = await server_for(tmp_path)
    try:
        started = await call(server, "start_agent", {"symbols": [SYMBOL], "quote": "200"})
        agent_id = text(started).split()[0]
        briefing = text(await call(server, "get_briefing", {"agent_id": agent_id}))
        limits = "orders left this hour 6 of 6, loss left today 10 USDT, position used 0% of 60%"
        assert f"Limits: {limits}" in briefing
        assert "Since last wake:" in briefing
        assert "started with 200 USDT" in briefing
        assert "started started" not in briefing
        agent = text(await call(server, "get_agent", {"agent_id": agent_id}))
        assert "orders left this hour 6 of 6" in agent
        assert "daily loss room 10" in agent
        assert "position used 0% of 60%" in agent
    finally:
        await h.close()
