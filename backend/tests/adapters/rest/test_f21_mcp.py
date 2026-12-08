"""F21 MCP: list_bots and preview_bot are listed and answer through the real MCP protocol in the
full app server (streamable HTTP at /mcp/, the same mount the agents use). No network: the fake
market knows BTCUSDT."""

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from rest_support import BASE_URL, COIN_HOUR, COIN_RAW, COIN_T0, coin_services, make_services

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


def test_f21_list_bots_and_preview_bot_over_the_mcp_protocol(tmp_path: Path) -> None:
    services = make_services(tmp_path / "db.sqlite")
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
        assert {"list_bots", "preview_bot", "backtest_bot", "start_bot"} <= names

        bots = _call(api, session, 3, "list_bots", {})
        assert bots["isError"] is False
        bot_text = "\n".join(block["text"] for block in bots["content"])
        assert "grid" in bot_text and "dca" in bot_text and "rebalance" in bot_text

        preview = _call(
            api,
            session,
            4,
            "preview_bot",
            {
                "bot": "grid",
                "symbol": "BTCUSDT",
                "params": {
                    "investment": 300,
                    "lower_price": 90,
                    "upper_price": 110,
                    "grids": 4,
                },
                "reference_price": "100",
            },
        )
        assert preview["isError"] is False
        preview_text = preview["content"][0]["text"]
        assert preview_text.startswith("grid BTCUSDT: 5 levels"), preview_text


def _session_for(api: TestClient) -> str | None:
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
    return session


def test_f21_mcp_rebalance_preview_takes_the_prices_it_is_given(tmp_path: Path) -> None:
    with TestClient(create_app(coin_services(tmp_path / "db.sqlite")), base_url=BASE_URL) as api:
        session = _session_for(api)
        result = _call(
            api,
            session,
            2,
            "preview_bot",
            {
                "bot": "rebalance",
                "params": COIN_RAW,
                "prices": {"BTCUSDT": "20000", "ETHUSDT": "1000", "BNBUSDT": "300"},
            },
        )
    assert result["isError"] is False
    assert result["content"][0]["text"] == (
        "rebalance initial orders: BUY 0.025 BTCUSDT, BUY 0.3 ETHUSDT, BUY 0.633 BNBUSDT"
    )
    assert result["structuredContent"]["timeframe"] == "1h"


def test_f21_mcp_rebalance_backtest_counts_and_saves_the_run(tmp_path: Path) -> None:
    with TestClient(create_app(coin_services(tmp_path / "db.sqlite")), base_url=BASE_URL) as api:
        session = _session_for(api)
        result = _call(
            api,
            session,
            2,
            "backtest_bot",
            {
                "bot": "rebalance",
                "params": COIN_RAW,
                "start": COIN_T0,
                "end": COIN_T0 + 40 * COIN_HOUR,
            },
        )
        listed = _call(api, session, 3, "list_runs", {})
    assert result["isError"] is False
    structured = result["structuredContent"]
    assert structured["run_id"].startswith("r-")
    assert structured["status"] == "done"
    assert "rebalance P&L" in result["content"][0]["text"]
    assert structured["bot_numbers"]["rebalances"] >= 1
    assert structured["run_id"] in listed["content"][0]["text"]


def test_f21_mcp_rebalance_start_is_refused_without_live_trading(tmp_path: Path) -> None:
    with TestClient(create_app(coin_services(tmp_path / "db.sqlite")), base_url=BASE_URL) as api:
        session = _session_for(api)
        result = _call(api, session, 2, "start_bot", {"bot": "rebalance", "params": COIN_RAW})
    assert result["isError"] is True
    assert "live_unavailable" in result["content"][0]["text"]
