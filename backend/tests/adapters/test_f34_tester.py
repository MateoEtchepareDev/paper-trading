"""F34 through the interfaces (AC7): MCP and REST return the same session report and the same
comparison; the REST routes keep the host and origin checks; the report tools are registered
when the reports are configured."""

import asyncio
import dataclasses
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

from adapters.rest.rest_support import BASE_URL, make_services
from application.f31_support import NOW, SYMBOL, build, closed_at, request
from application.f34_support import reports_for
from application.test_f34_outcomes import END_K, play, set_closes
from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from papertrading.adapters.inbound.mcp.agent_tools import AgentTools
from papertrading.main import create_app

HOUR_MS = 3_600_000
FOREIGN_HOST = {"host": "evil.example"}
FOREIGN_ORIGIN = {"origin": "https://evil.example"}


def run_call[T](call: Awaitable[T]) -> T:
    async def go() -> T:
        return await call

    return asyncio.run(go())


def scenario(tmp_path: Path) -> tuple[Any, str, Any]:
    """A played session on a harness, with its reports. Runs on its own loop."""

    async def run() -> tuple[Any, str]:
        h = await build(tmp_path)
        set_closes(h)
        view = await h.agents.start(_request())
        aid = view.record.config.agent_id
        await play(h, aid)
        h.clock.now = closed_at(END_K)
        await h.agents.poll_all()
        return h, aid

    h, aid = asyncio.run(run())
    return h, aid, reports_for(h)


def _request() -> Any:
    return request("200", timeframe="1m", silent_pause=False)


def tools_for(h: Any, reports: Any) -> AgentTools:
    return AgentTools(h.agents, None, reports)


def test_rest_and_mcp_return_the_same_session_report(tmp_path: Path) -> None:
    h, aid, reports = scenario(tmp_path)
    services = dataclasses.replace(
        make_services(tmp_path / "rest.sqlite"), agents=h.agents, reports=reports
    )
    api = TestClient(create_app(services), base_url=BASE_URL)
    rest = api.get(f"/api/agents/{aid}/report")
    assert rest.status_code == 200, rest.text
    result = run_call(tools_for(h, reports).get_agent_report(aid))
    assert not result.isError
    assert result.structuredContent == rest.json()
    assert rest.json()["decisions"]["count"] == 5


def test_rest_and_mcp_return_the_same_comparison(tmp_path: Path) -> None:
    h, aid, reports = scenario(tmp_path)
    services = dataclasses.replace(
        make_services(tmp_path / "rest.sqlite"), agents=h.agents, reports=reports
    )
    api = TestClient(create_app(services), base_url=BASE_URL)
    query = {"symbol": SYMBOL, "start": NOW - HOUR_MS, "end": NOW + HOUR_MS}
    rest = api.get("/api/compare/modes", params=query)
    assert rest.status_code == 200, rest.text
    result = run_call(
        tools_for(h, reports).compare_modes(SYMBOL, NOW - HOUR_MS, NOW + HOUR_MS, False)
    )
    assert result.structuredContent == rest.json()
    assert [row["id"] for row in rest.json()["rows"]] == [aid]


def test_the_report_routes_keep_host_and_origin_checks(tmp_path: Path) -> None:
    h, aid, reports = scenario(tmp_path)
    services = dataclasses.replace(
        make_services(tmp_path / "rest.sqlite"), agents=h.agents, reports=reports
    )
    api = TestClient(create_app(services), base_url=BASE_URL)
    checks = [
        api.get(f"/api/agents/{aid}/report", headers=FOREIGN_HOST),
        api.get(
            "/api/compare/modes",
            params={"symbol": SYMBOL, "start": 0, "end": 1},
            headers=FOREIGN_HOST,
        ),
        api.get(f"/api/agents/{aid}/report", headers=FOREIGN_ORIGIN),
    ]
    assert [c.status_code for c in checks] == [421, 421, 403]


def test_the_report_tools_are_registered_with_reports(tmp_path: Path) -> None:
    h, _, reports = scenario(tmp_path)

    async def names() -> set[str]:
        server = FastMCP("agents-test")
        tools_for(h, reports).register(server)
        async with create_connected_server_and_client_session(server) as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    found = asyncio.run(names())
    assert {"get_agent_report", "compare_modes"} <= found


def test_the_report_tools_refuse_without_reports(tmp_path: Path) -> None:
    h, aid, _ = scenario(tmp_path)
    result = run_call(AgentTools(h.agents).get_agent_report(aid))
    assert result.isError
