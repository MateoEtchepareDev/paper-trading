"""F13 REST routes: the same results as MCP (AC1), run status codes (AC6), errors (AC5), OpenAPI
(AC7) and the equity downsampling."""

import asyncio
import random
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from application.test_run_backtest import END, NOW, START, T0
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult
from rest_support import BASE_URL, make_services

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.rest.errors import status_for
from papertrading.adapters.inbound.rest.routes.runs import downsample
from papertrading.domain.engine.step import EquityPoint
from papertrading.main import build_tools, create_app
from papertrading.services import Services

CODE = "def on_candle(ctx):\n    pass\n"
RUN = {"symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": END, "code": CODE}
DOWNLOAD = {"symbol": "BTCUSDT", "timeframe": "1h", "start": T0, "end": NOW}


async def _mcp(services: Services, calls: list[tuple[str, dict[str, Any]]]) -> list[CallToolResult]:
    server = build_mcp_server(build_tools(services))
    out: list[CallToolResult] = []
    async with create_connected_server_and_client_session(server) as client:
        for name, args in calls:
            out.append(await client.call_tool(name, args))
    return out


def _poll(client: TestClient, run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 20
    while True:
        body = client.get(f"/api/runs/{run_id}").json()
        if body["status"] in ("done", "failed") or time.monotonic() > deadline:
            return body
        time.sleep(0.05)


def test_rest_and_mcp_give_the_same_run_metrics_and_fingerprint(tmp_path: Path) -> None:
    rest_services = make_services(tmp_path / "rest.sqlite")
    with TestClient(create_app(rest_services), base_url=BASE_URL) as client:
        assert client.post("/api/data/download", json=DOWNLOAD).status_code == 200
        response = client.post("/api/runs?wait=5", json=RUN)
    assert response.status_code == 200
    rest_run = response.json()

    mcp_services = make_services(tmp_path / "mcp.sqlite")
    _, ran = asyncio.run(
        _mcp(
            mcp_services,
            [
                ("download_data", DOWNLOAD),
                ("run_backtest", {**RUN, "start": START, "end": END}),
            ],
        )
    )
    mcp_run = ran.structuredContent or {}
    assert rest_run["fingerprint"] is not None
    assert rest_run["fingerprint"] == mcp_run["fingerprint"]
    assert rest_run["metrics"] == mcp_run["metrics"]


def test_rest_and_mcp_validate_the_same_way(tmp_path: Path) -> None:
    services = make_services(tmp_path / "db.sqlite")
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        client.post("/api/data/download", json=DOWNLOAD)
        rest = client.post(
            "/api/strategies/validate",
            json={"code": CODE, "symbol": "BTCUSDT", "timeframe": "1h"},
        ).json()
    _, mcp_result = asyncio.run(
        _mcp(
            make_services(tmp_path / "mcp.sqlite"),
            [
                ("download_data", DOWNLOAD),
                ("validate_strategy", {"code": CODE, "symbol": "BTCUSDT", "timeframe": "1h"}),
            ],
        )
    )
    mcp = mcp_result.structuredContent or {}
    assert rest["ok"] is True and mcp["ok"] is True
    for key in ("params", "warmup", "bars", "intents"):
        assert rest[key] == mcp[key]


def test_rest_and_mcp_report_the_same_error_code(tmp_path: Path) -> None:
    services = make_services(tmp_path / "db.sqlite")
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        rest = client.get("/api/runs/r-00000000")
    [mcp_result] = asyncio.run(
        _mcp(make_services(tmp_path / "mcp.sqlite"), [("get_run", {"run_id": "r-00000000"})])
    )
    assert rest.status_code == 404
    assert rest.json()["error"]["code"] == (mcp_result.structuredContent or {})["error"]["code"]


def test_run_list_and_compare_match_mcp(tmp_path: Path) -> None:
    services = make_services(tmp_path / "db.sqlite")
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        client.post("/api/data/download", json=DOWNLOAD)
        first = client.post("/api/runs?wait=5", json=RUN).json()
        second = client.post("/api/runs?wait=5", json={**RUN, "seed": 3}).json()
        listing = client.get("/api/runs").json()
        compare = client.get(f"/api/runs/compare?ids={first['run_id']},{second['run_id']}").json()
    assert listing["total"] == 2
    assert {row["run_id"] for row in listing["runs"]} == {first["run_id"], second["run_id"]}
    assert compare["differences"] == ["settings"]
    assert {row["run_id"] for row in compare["runs"]} == {first["run_id"], second["run_id"]}


def test_post_runs_gives_202_then_the_run(api: TestClient) -> None:
    api.post("/api/data/download", json=DOWNLOAD)
    response = api.post("/api/runs", json=RUN)
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    finished = _poll(api, run_id)
    assert finished["status"] == "done"
    assert api.get(f"/api/runs/{run_id}").json()["metrics"] is not None


def test_wait_returns_200_with_the_finished_run(api: TestClient) -> None:
    api.post("/api/data/download", json=DOWNLOAD)
    response = api.post("/api/runs?wait=5", json=RUN)
    assert response.status_code == 200
    assert response.json()["status"] == "done"


def test_wait_above_the_limit_is_rejected(api: TestClient) -> None:
    response = api.post("/api/runs?wait=99999", json=RUN)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_run_pages_and_equity_endpoints_respond(api: TestClient) -> None:
    api.post("/api/data/download", json=DOWNLOAD)
    run_id = api.post("/api/runs?wait=5", json=RUN).json()["run_id"]
    assert api.get(f"/api/runs/{run_id}/trades?limit=500").json()["limit"] == 500
    assert api.get(f"/api/runs/{run_id}/orders").status_code == 200
    assert api.get(f"/api/runs/{run_id}/fills").status_code == 200
    assert api.get(f"/api/runs/{run_id}/logs").status_code == 200
    equity = api.get(f"/api/runs/{run_id}/equity?points=10").json()
    assert equity["total"] >= len(equity["points"])
    assert api.get(f"/api/runs/{run_id}/trades?limit=501").status_code == 400


def test_run_without_code_or_strategy_is_rejected(api: TestClient) -> None:
    body = {"symbol": "BTCUSDT", "timeframe": "1h", "start": START, "end": END}
    response = api.post("/api/runs", json=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_strategy_save_list_and_versions(api: TestClient) -> None:
    saved = api.post("/api/strategies", json={"name": "momentum", "code": CODE, "note": "v1"})
    assert saved.status_code == 200
    assert saved.json()["version"] == 1
    again = api.post("/api/strategies", json={"name": "momentum", "code": CODE})
    assert again.json()["created"] is False
    listing = api.get("/api/strategies").json()
    assert listing[0]["name"] == "momentum" and listing[0]["versions"] == 1
    versions = api.get("/api/strategies/momentum").json()
    assert [v["version"] for v in versions] == [1]
    detail = api.get("/api/strategies/momentum/1").json()
    assert detail["code"] == CODE and "warmup" in detail
    missing = api.get("/api/strategies/momentum/9")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "strategy_not_found"


def test_run_by_strategy_name_records_the_version(api: TestClient) -> None:
    api.post("/api/data/download", json=DOWNLOAD)
    api.post("/api/strategies", json={"name": "momentum", "code": CODE})
    body = {
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "start": START,
        "end": END,
        "strategy": "momentum",
    }
    run = api.post("/api/runs?wait=5", json=body).json()
    assert run["request"]["strategy"] == "momentum"
    assert run["request"]["strategy_version"] == 1


def test_guide_and_data_routes(api: TestClient) -> None:
    guide = api.get("/api/guide").json()
    assert guide["guide"] == "guide text"
    assert "momentum" in guide["examples"]
    assert guide["holdout"] == "holdout: off"
    assert api.get("/api/data").json() == []


def test_settings_are_readable_without_a_token(api: TestClient) -> None:
    settings = api.get("/api/settings").json()
    assert settings["holdout_pct"] == 0.0
    assert settings["attempts_epoch"] == 1
    assert settings["limits"]["max_live_runs"] == 3


def test_validation_error_names_the_field(api: TestClient) -> None:
    response = api.post("/api/data/download", json={"timeframe": "1h", "start": 1, "end": 2})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert error["details"]["location"] == "symbol"
    assert "symbol" in error["message"]


def test_unexpected_error_is_a_500_without_traceback(services: Services) -> None:
    def boom() -> None:
        raise RuntimeError("secret internals")

    services.market.list = lambda: boom()  # type: ignore[method-assign,assignment,return-value]
    with TestClient(
        create_app(services), base_url=BASE_URL, raise_server_exceptions=False
    ) as client:
        response = client.get("/api/data")
    assert response.status_code == 500
    text = response.text
    assert response.json()["error"]["code"] == "internal_error"
    assert "secret internals" not in text and "Traceback" not in text


def test_openapi_lists_every_route_with_a_summary(api: TestClient) -> None:
    spec = api.get("/api/openapi.json").json()
    expected = {
        ("get", "/api/guide"),
        ("get", "/api/data"),
        ("post", "/api/data/download"),
        ("post", "/api/strategies/validate"),
        ("get", "/api/strategies"),
        ("post", "/api/strategies"),
        ("get", "/api/strategies/{name}"),
        ("get", "/api/strategies/{name}/{version}"),
        ("post", "/api/runs"),
        ("get", "/api/runs"),
        ("get", "/api/runs/compare"),
        ("get", "/api/runs/{run_id}"),
        ("get", "/api/runs/{run_id}/trades"),
        ("get", "/api/runs/{run_id}/equity"),
        ("get", "/api/runs/{run_id}/orders"),
        ("get", "/api/runs/{run_id}/fills"),
        ("get", "/api/runs/{run_id}/logs"),
        ("post", "/api/runs/{run_id}/holdout"),
        ("get", "/api/settings"),
        ("put", "/api/settings/holdout"),
        ("post", "/api/settings/attempts/reset"),
    }
    found = {
        (method, path)
        for path, ops in spec["paths"].items()
        if path.startswith("/api/")
        for method in ops
    }
    assert expected <= found
    for path, ops in spec["paths"].items():
        if path.startswith("/api/"):
            for method, op in ops.items():
                assert op.get("summary"), (method, path)
    assert api.get("/api/docs").status_code == 200


def test_downsample_keeps_first_last_minimum_and_maximum() -> None:
    rng = random.Random(7)
    points = [EquityPoint(i, Decimal(str(rng.uniform(100, 200)))) for i in range(10_000)]
    kept = downsample(points, 50)
    assert len(kept) <= 50
    assert kept[0] is points[0] and kept[-1] is points[-1]
    lowest = min(points, key=lambda p: p.equity)
    highest = max(points, key=lambda p: p.equity)
    assert lowest in kept and highest in kept
    assert downsample(points[:20], 50) == points[:20]


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("invalid_request", 400),
        ("import_not_allowed", 400),
        ("order_args", 400),
        ("strategy_syntax", 400),
        ("strategy_params", 400),
        ("strategy_not_found", 404),
        ("run_not_found", 404),
        ("order_not_found", 404),
        ("holdout_period", 409),
        ("holdout_off", 409),
        ("admin_required", 401),
        ("sandbox_unavailable", 503),
        ("data_unavailable", 503),
        ("internal_error", 500),
        ("no_data", 409),
    ],
)
def test_each_error_code_maps_to_its_status(code: str, status: int) -> None:
    assert status_for(code) == status
