"""F22 surfaces: the sweep tools through the real MCP protocol (AC7) and the REST routes.

The fixture is the one in application/f22_support: on the spike path the best run is
(qty 3, ext 11) with a return of 26.7%, and its neighbours give the isolated_peak warning."""

import json
import time
from collections.abc import Iterator
from typing import Any

import pytest
from application.f22_support import CODE, END, START, build_rig, services_for
from fastapi.testclient import TestClient
from rest_support import BASE_URL

from papertrading.main import create_app

HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}
GRID = {"qty": [1, 2, 3], "ext": [2, 5, 7, 11]}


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


def _session(api: TestClient) -> str | None:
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


def _poll(api: TestClient, session: str | None, sweep_id: str, request_id: int) -> dict[str, Any]:
    for attempt in range(600):
        result = _call(
            api,
            session,
            request_id + attempt,
            "get_sweep",
            {"sweep_id": sweep_id, "x": "ext", "y": "qty"},
        )
        if result["structuredContent"]["status"] != "running":
            return result
        time.sleep(0.02)
    raise AssertionError("the sweep did not finish")


@pytest.fixture
def api_and_rig(tmp_path: Any) -> Iterator[tuple[TestClient, Any]]:
    rig = build_rig(tmp_path / "db.sqlite", spike=True)
    with TestClient(create_app(services_for(rig)), base_url=BASE_URL) as api:
        yield api, rig


def test_ac7_run_sweep_poll_and_read_the_warning_over_mcp(
    api_and_rig: tuple[TestClient, Any],
) -> None:
    api, _ = api_and_rig
    session = _session(api)
    listed = _rpc(api, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session).json()
    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert {"run_sweep", "get_sweep", "cancel_sweep"} <= names

    started = _call(
        api,
        session,
        3,
        "run_sweep",
        {
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": START,
            "end": END,
            "code": CODE,
            "grid": GRID,
        },
    )
    assert started["isError"] is False
    sweep_id = started["structuredContent"]["sweep_id"]
    assert started["structuredContent"]["attempts"] == 12  # 3 x 4, counted before any run

    view = _poll(api, session, sweep_id, 100)
    data = view["structuredContent"]
    assert data["status"] == "done"
    assert data["attempts"] == 12
    assert data["progress"]["done"] == 11 and data["progress"]["failed"] == 1
    # Best (qty 3, ext 11) on the spike path, see below.
    assert data["best"]["params"] == {"qty": 3, "ext": 11}
    # The MCP tool uses the default 2 bps slippage: 3 * (999.8 - 110.022) / 100 = 26.69334.
    assert data["best"]["score"] == pytest.approx(26.69334, abs=1e-6)
    assert [w["code"] for w in data["warnings"]] == ["isolated_peak"]
    text = "\n".join(block["text"] for block in view["content"])
    assert "isolated peak" in text
    assert data["heatmap"]["cells"][2][3] == pytest.approx(26.69334, abs=1e-6)

    cancelled = _call(api, session, 200, "cancel_sweep", {"sweep_id": sweep_id})
    assert cancelled["structuredContent"]["status"] == "done"  # nothing left to stop


def test_mcp_refuses_a_bad_grid_with_its_location(api_and_rig: tuple[TestClient, Any]) -> None:
    api, rig = api_and_rig
    session = _session(api)
    result = _call(
        api,
        session,
        4,
        "run_sweep",
        {
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": START,
            "end": END,
            "code": CODE,
            "grid": {"nope": [1, 2]},
        },
    )
    assert result["isError"] is True
    assert "grid.nope" in result["content"][0]["text"]
    assert rig.attempts() == 0


def test_rest_starts_reads_lists_and_cancels_a_sweep(api_and_rig: tuple[TestClient, Any]) -> None:
    api, _ = api_and_rig
    body = {
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "start": START,
        "end": END,
        "code": CODE,
        "grid": GRID,
    }
    started = api.post("/api/sweeps", json=body)
    assert started.status_code == 200, started.text
    sweep_id = started.json()["sweep_id"]
    assert started.json()["attempts"] == 12
    view: dict[str, Any] = {}
    for _ in range(600):
        view = api.get(f"/api/sweeps/{sweep_id}", params={"x": "ext", "y": "qty"}).json()
        if view["status"] != "running":
            break
        time.sleep(0.02)
    assert view["status"] == "done"
    assert view["heatmap"]["x"]["name"] == "ext"
    # Cell (qty 1, ext 2): (p_3 * 0.9998 - 110 * 1.0002) / 100 = (129.974 - 110.022) / 100.
    assert view["heatmap"]["cells"][0][0] == pytest.approx(0.19952, abs=1e-6)
    assert view["heatmap"]["cells"][0][0] == pytest.approx(
        0.2 * 0 + 0.2 * 0 + 10.0 * 0 + 0.0, abs=5
    )
    listed = api.get("/api/sweeps").json()["sweeps"]
    assert [item["sweep_id"] for item in listed] == [sweep_id]
    assert api.post("/api/sweeps/S-00000000/cancel").status_code == 404


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_rest_refuses_a_non_finite_initial_quote_and_starts_nothing(
    api_and_rig: tuple[TestClient, Any], value: str
) -> None:
    api, rig = api_and_rig
    body = {
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "start": START,
        "end": END,
        "code": CODE,
        "grid": GRID,
        "initial_quote": "__V__",
    }
    raw = json.dumps(body).replace('"__V__"', value)
    response = api.post(
        "/api/sweeps", content=raw, headers={"content-type": "application/json"}
    )
    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert error["details"]["location"] == "initial_quote"
    assert rig.attempts() == 0


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_mcp_refuses_a_non_finite_initial_quote_and_starts_nothing(
    api_and_rig: tuple[TestClient, Any], value: str
) -> None:
    api, rig = api_and_rig
    session = _session(api)
    arguments = {
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "start": START,
        "end": END,
        "code": CODE,
        "grid": GRID,
        "initial_quote": "__V__",
    }
    body = {
        "jsonrpc": "2.0",
        "id": 6,
        "method": "tools/call",
        "params": {"name": "run_sweep", "arguments": arguments},
    }
    raw = json.dumps(body).replace('"__V__"', value)
    headers = {**HEADERS, **({"mcp-session-id": session} if session else {})}
    response = api.post("/mcp/", content=raw, headers=headers)
    result = response.json()["result"]
    assert result["isError"] is True
    assert "initial_quote" in result["content"][0]["text"]
    assert rig.attempts() == 0


def test_rest_sweep_takes_an_optional_metric_and_refuses_an_unknown_one(
    api_and_rig: tuple[TestClient, Any],
) -> None:
    api, rig = api_and_rig
    body = {
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "start": START,
        "end": END,
        "code": CODE,
        "grid": GRID,
    }
    started = api.post("/api/sweeps", json={**body, "metric": "sharpe"})
    assert started.status_code == 200, started.text
    assert started.json()["metric"] == "sharpe"
    default = api.post("/api/sweeps", json=body)
    assert default.status_code == 200, default.text
    assert default.json()["metric"] == "total_return"
    before = rig.attempts()
    refused = api.post("/api/sweeps", json={**body, "metric": "nonsense"})
    assert refused.status_code == 400
    assert "metric" in refused.text
    assert rig.attempts() == before
