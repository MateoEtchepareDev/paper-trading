"""F28 phase B: a funding arbitrage bot started, read and stopped through the MCP protocol in the
full app server (streamable HTTP at /mcp/). The legs are the fakes of the application tests, so
the bot numbers are the hand numbers: 1,000 USDT investment, 0.018 BTC at 50,000."""

from dataclasses import replace
from pathlib import Path
from typing import Any

from application.f28_live_support import Clock, D, FakeRates, FakeShort, FakeSpot, FakeSymbols
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.funding_arb_store import SqliteFundingArbStore
from papertrading.application.funding_arb_live import FundingArbLive
from papertrading.main import create_app

HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}


def _rpc(api: TestClient, body: dict[str, Any], session: str | None) -> Any:
    headers = {**HEADERS, **({"mcp-session-id": session} if session else {})}
    response = api.post("/mcp/", json=body, headers=headers)
    assert response.status_code in (200, 202), response.text
    return response


def _call(
    api: TestClient, session: str | None, request_id: int, name: str, args: dict[str, Any]
) -> Any:
    body = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }
    return _rpc(api, body, session).json()["result"]


def test_f28_start_and_status_of_a_funding_bot_over_the_mcp_protocol(tmp_path: Path) -> None:
    clock = Clock()
    spot = FakeSpot(D(5000), D(50000))
    short = FakeShort(D(10000), D(50000))
    funding = FundingArbLive(
        SqliteFundingArbStore(Database(tmp_path / "funding.sqlite")),
        spot,
        short,
        FakeRates(clock),
        FakeSymbols(),
        clock,
        new_id=lambda: "fa-mcp",
    )
    services = replace(make_services(tmp_path / "db.sqlite"), funding=funding)
    with TestClient(create_app(services), base_url=BASE_URL) as api:
        init = _rpc(
            api,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            },
            None,
        )
        session = init.headers.get("mcp-session-id")
        _rpc(api, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session)

        listed = _rpc(api, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session).json()
        names = {tool["name"] for tool in listed["result"]["tools"]}
        assert {"start_bot", "get_bot", "stop_bot"} <= names

        started = _call(
            api,
            session,
            3,
            "start_bot",
            {
                "bot": "funding_arb",
                "params": {"symbol": "BTCUSDT", "investment": 1000},
            },
        )
        assert started["isError"] is False
        assert started["structuredContent"]["bot_id"] == "fa-mcp"
        assert started["structuredContent"]["status"] == "open"
        assert short.short["fa-mcp"] == D("0.018")
        assert spot.main == D(4000)

        status = _call(api, session, 4, "get_bot", {"bot_id": "fa-mcp"})
        assert status["isError"] is False
        assert status["structuredContent"]["quantity"] == "0.018"
        assert D(status["structuredContent"]["bot_numbers"]["fees"]) == D("1.35")

        missing = _call(api, session, 5, "get_bot", {"bot_id": "fa-none"})
        assert missing["isError"] is True
