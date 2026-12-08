"""F36 AC2: an allowed host (for a container) needs a valid session token and reaches only MCP;
loopback and the origin checks are unchanged; PT_ALLOWED_HOSTS takes comma-separated names."""

import asyncio
import dataclasses
from pathlib import Path
from typing import Any

import pytest
from application.f31_support import SYMBOL, build
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.application.agent_tokens import AgentTokens
from papertrading.config import Settings
from papertrading.main import create_app

DOCKER_HOST = {"host": "host.docker.internal:8710"}
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def _app(tmp_path: Path, allowed: list[str]) -> tuple[TestClient, Any]:
    harness = asyncio.run(build(tmp_path))
    services = make_services(tmp_path / "rest.sqlite", allowed_hosts=allowed)
    tokens = AgentTokens(harness.store, harness.store, harness.clock)
    services = dataclasses.replace(services, agents=harness.agents, agent_tokens=tokens)
    return TestClient(create_app(services), base_url=BASE_URL), harness


def test_settings_split_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().allowed_hosts == []
    monkeypatch.setenv("PT_ALLOWED_HOSTS", "host.docker.internal, box.local ,")
    assert Settings().allowed_hosts == ["host.docker.internal", "box.local"]


def test_without_the_setting_the_docker_host_is_refused(tmp_path: Path) -> None:
    api, _ = _app(tmp_path, [])
    with api:
        response = api.get("/health", headers=DOCKER_HOST)
        assert response.status_code == 421
        assert response.json()["error"]["code"] == "host_not_allowed"


def test_loopback_is_unchanged_with_an_allowed_host(tmp_path: Path) -> None:
    api, _ = _app(tmp_path, ["host.docker.internal"])
    with api:
        assert api.get("/health", headers={"host": "127.0.0.1:8710"}).status_code == 200
        assert api.get("/health", headers={"host": "localhost"}).status_code == 200
        assert api.get("/health", headers={"host": "evil.example"}).status_code == 421


def test_the_allowed_host_needs_a_token(tmp_path: Path) -> None:
    api, _ = _app(tmp_path, ["host.docker.internal"])
    with api:
        response = api.get("/health", headers=DOCKER_HOST)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "token_required"
        admin = api.get(
            "/health", headers={**DOCKER_HOST, "authorization": f"Bearer {ADMIN_TOKEN}"}
        )
        assert admin.status_code == 401
        assert admin.json()["error"]["code"] == "token_required"


def test_an_invalid_token_is_refused_on_the_allowed_host(tmp_path: Path) -> None:
    api, _ = _app(tmp_path, ["host.docker.internal"])
    with api:
        bad = {**DOCKER_HOST, "authorization": "Bearer ptk_made-up"}
        response = api.post("/mcp/", json=INIT, headers={**MCP_HEADERS, **bad})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "token_invalid"


def test_a_valid_token_reaches_mcp_on_the_allowed_host_only(tmp_path: Path) -> None:
    api, _ = _app(tmp_path, ["host.docker.internal"])
    with api:
        started = api.post(
            "/api/agents", json={"symbols": [SYMBOL], "quote": "200", "timeframe": "1m"}
        )
        agent_id = started.json()["agent_id"]
        issued = api.post(
            f"/api/agents/{agent_id}/tokens",
            headers={"authorization": f"Bearer {ADMIN_TOKEN}"},
        )
        token = issued.json()["token"]
        bearer = {**DOCKER_HOST, "authorization": f"Bearer {token}"}
        listed = api.post("/mcp/", json=INIT, headers={**MCP_HEADERS, **bearer})
        assert listed.status_code == 200
        assert "result" in listed.json()
        rest = api.get("/api/agents", headers=bearer)
        assert rest.status_code == 403
        assert rest.json()["error"]["code"] == "token_scope"


def test_origin_checks_are_unchanged(tmp_path: Path) -> None:
    api, _ = _app(tmp_path, ["host.docker.internal"])
    with api:
        foreign = {"origin": "https://evil.example"}
        assert api.get("/health", headers={"host": "127.0.0.1", **foreign}).status_code == 403
        local = {"origin": "http://127.0.0.1:8710"}
        assert api.get("/health", headers={"host": "127.0.0.1", **local}).status_code == 200
