"""F23 surfaces: the bar_magnifier setting through REST, MCP, sweeps and bot backtests (AC5).

The fixture is application/f22_support (hourly candles, no OCO, so the counts are zero here; the
engine and run tests in backend/tests/application/test_f23_magnifier_run.py decide the fills)."""

import time
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from application.f22_support import CODE, END, START, build_rig, services_for
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.application.bots import BotService
from papertrading.main import create_app

HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}
GRID = {"qty": [1, 2, 3], "ext": [2, 5, 7, 11]}
COUNTS = {
    "ambiguous_candles",
    "magnifier_resolved",
    "magnifier_missing",
    "magnifier_still_ambiguous",
}


@pytest.fixture
def api_and_rig(tmp_path: Any) -> Iterator[tuple[TestClient, Any]]:
    rig = build_rig(tmp_path / "db.sqlite", spike=True)
    with TestClient(create_app(services_for(rig)), base_url=BASE_URL) as api:
        yield api, rig


def _wait_sweep(api: TestClient, sweep_id: str) -> dict[str, Any]:
    view: dict[str, Any] = {}
    for _ in range(600):
        view = api.get(f"/api/sweeps/{sweep_id}", params={"x": "ext", "y": "qty"}).json()
        if view["status"] != "running":
            return view
        time.sleep(0.02)
    raise AssertionError("the sweep did not finish")


def test_ac5_rest_run_stores_the_setting_and_the_counts(
    api_and_rig: tuple[TestClient, Any],
) -> None:
    api, _ = api_and_rig
    body = {"symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": END, "code": CODE}
    run = api.post("/api/runs?wait=5", json={**body, "bar_magnifier": True}).json()
    assert run["status"] == "done", run
    assert run["request"]["bar_magnifier"] is True
    report = api.get(f"/api/runs/{run['run_id']}/report").json()
    assert set(report["metrics"]) >= COUNTS
    assert {key: report["metrics"][key] for key in COUNTS} == {
        "ambiguous_candles": 0,
        "magnifier_resolved": 0,
        "magnifier_missing": 0,
        "magnifier_still_ambiguous": 0,
    }
    off = api.post("/api/runs?wait=5", json=body).json()
    assert off["request"]["bar_magnifier"] is False
    assert off["run_id"] != run["run_id"]  # a different attempt, so a different run


def test_ac5_rest_sweep_passes_the_setting_and_turning_it_on_is_a_new_attempt(
    api_and_rig: tuple[TestClient, Any],
) -> None:
    api, rig = api_and_rig
    body = {"symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": END, "code": CODE}
    first = api.post("/api/sweeps", json={**body, "grid": GRID, "bar_magnifier": True}).json()
    assert first["attempts"] == 12
    _wait_sweep(api, first["sweep_id"])
    run = api.get(f"/api/runs/{first['run_ids'][0]}").json()
    assert run["request"]["bar_magnifier"] is True
    second = api.post("/api/sweeps", json={**body, "grid": GRID}).json()
    assert second["attempts"] == 12  # the same grid with the setting off: 12 new attempts
    _wait_sweep(api, second["sweep_id"])
    assert rig.attempts() == 24


def test_ac5_mcp_run_backtest_takes_the_setting(api_and_rig: tuple[TestClient, Any]) -> None:
    api, _ = api_and_rig
    session = _session(api)
    result = _call(
        api,
        session,
        2,
        "run_backtest",
        {
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": START,
            "end": END,
            "code": CODE,
            "bar_magnifier": True,
        },
    )
    assert not result["isError"], result
    run_id = result["structuredContent"]["run_id"]
    assert api.get(f"/api/runs/{run_id}").json()["request"]["bar_magnifier"] is True


async def test_ac5_bot_backtest_passes_the_setting_to_the_run(tmp_path: Any) -> None:
    services = make_services(tmp_path / "db.sqlite")
    captured: list[Any] = []

    class CapturingBacktests:
        async def execute(self, req: Any) -> Any:
            captured.append(req)
            return None

    service = BotService(services.strategies, CapturingBacktests(), None, services.market)  # type: ignore[arg-type]
    await service.backtest(
        "grid",
        {"investment": 400, "lower_price": 90, "upper_price": 110, "grids": 4},
        "BTCUSDT",
        "1h",
        START,
        END,
        Decimal("10000"),
        bar_magnifier=True,
    )
    assert captured[0].bar_magnifier is True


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
