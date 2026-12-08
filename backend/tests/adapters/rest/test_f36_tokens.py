"""F36 AC1: session-scoped MCP tokens. Shown once, stored hashed, usable only for the listed MCP
tools and only for their own session; revoked and ended with the session; never logged."""

import asyncio
import dataclasses
import logging
from pathlib import Path
from typing import Any

import pytest
from application.f31_support import SYMBOL, build
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.application.agent_tokens import AgentTokens
from papertrading.main import create_app

AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}
API = "/api/agents"
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def _client(tmp_path: Path) -> tuple[TestClient, Any]:
    harness = asyncio.run(build(tmp_path))
    services = make_services(tmp_path / "rest.sqlite")
    tokens = AgentTokens(harness.store, harness.store, harness.clock)
    services = dataclasses.replace(services, agents=harness.agents, agent_tokens=tokens)
    return TestClient(create_app(services), base_url=BASE_URL), harness


def _start(api: TestClient) -> str:
    response = api.post(API, json={"symbols": [SYMBOL], "quote": "200", "timeframe": "1m"})
    assert response.status_code == 200, response.text
    agent_id: str = response.json()["agent_id"]
    return agent_id


def _issue(api: TestClient, agent_id: str) -> str:
    response = api.post(f"{API}/{agent_id}/tokens", headers=AUTH)
    assert response.status_code == 200, response.text
    token: str = response.json()["token"]
    return token


def _call(api: TestClient, token: str, name: str, arguments: dict[str, Any]) -> Any:
    body = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    headers = {**MCP_HEADERS, "authorization": f"Bearer {token}"}
    return api.post("/mcp/", json=body, headers=headers)


def _text(response: Any) -> str:
    result = response.json()["result"]
    return str(result["content"][0]["text"])


def test_token_is_shown_once_and_only_its_hash_is_stored(tmp_path: Path, caplog: Any) -> None:
    api, _ = _client(tmp_path)
    caplog.set_level(logging.DEBUG)
    with api:
        agent_id = _start(api)
        token = _issue(api, agent_id)
        assert token.startswith("ptk_")
        assert set(api.post(f"{API}/{agent_id}/tokens", headers=AUTH).json()) == {
            "agent_id",
            "token",
            "tools",
        }
        assert _text(_call(api, token, "log_decision", _decision(agent_id)))
        db_bytes = b"".join(p.read_bytes() for p in tmp_path.glob("rest.sqlite*"))
        assert token.encode() not in db_bytes
        assert token not in caplog.text
        assert "ptk_" not in caplog.text


def test_issuing_needs_the_admin_token(tmp_path: Path) -> None:
    api, _ = _client(tmp_path)
    with api:
        agent_id = _start(api)
        response = api.post(f"{API}/{agent_id}/tokens")
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "admin_required"


def test_a_token_calls_its_own_session_through_listed_tools(tmp_path: Path) -> None:
    api, _ = _client(tmp_path)
    with api:
        agent_id = _start(api)
        token = _issue(api, agent_id)
        logged = _call(api, token, "log_decision", _decision(agent_id))
        assert "logged decision" in _text(logged)
        assert _call(api, token, "get_agent", {"agent_id": agent_id}).status_code == 200


def test_a_token_cannot_use_other_tools_or_another_session(tmp_path: Path) -> None:
    api, _ = _client(tmp_path)
    with api:
        mine = _start(api)
        other = _start(api)
        token = _issue(api, mine)
        refused = _call(api, token, "start_agent", {"symbols": [SYMBOL], "quote": "10"})
        assert refused.json()["result"]["isError"] is True
        assert "token_scope" in _text(refused)
        assert "token_scope" in _text(_call(api, token, "log_decision", _decision(other)))
        assert "token_scope" in _text(_call(api, token, "stop_agent", {"agent_id": mine}))
        assert "token_scope" in _text(_call(api, token, "get_wallet", {}))
        no_id = _call(api, token, "get_agent", {})
        assert "token_scope" in _text(no_id)
        assert "token_scope" in _text(_call(api, token, "log_decision", {"action": "hold"}))


def test_a_token_is_refused_on_rest_and_on_get(tmp_path: Path) -> None:
    api, _ = _client(tmp_path)
    with api:
        agent_id = _start(api)
        token = _issue(api, agent_id)
        bearer = {"authorization": f"Bearer {token}"}
        rest = api.get(f"{API}/{agent_id}", headers=bearer)
        assert rest.status_code == 403
        assert rest.json()["error"]["code"] == "token_scope"
        # GET (server stream) and DELETE (end session) get 405 with Allow: POST, which a
        # Streamable HTTP client takes as "POST only" rather than as a failure.
        for method in ("GET", "DELETE"):
            refused = api.request(method, "/mcp/", headers=bearer)
            assert refused.status_code == 405
            assert refused.headers["allow"] == "POST"


def test_revoked_and_ended_tokens_stop_working(tmp_path: Path) -> None:
    api, _ = _client(tmp_path)
    with api:
        first = _start(api)
        token = _issue(api, first)
        revoked = api.delete(f"{API}/{first}/tokens", headers=AUTH)
        assert revoked.status_code == 200
        assert revoked.json()["revoked"] == 1
        response = _call(api, token, "log_decision", _decision(first))
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "token_invalid"

        second = _start(api)
        live_token = _issue(api, second)
        assert api.post(f"{API}/{second}/stop", json={"close": False}).status_code == 200
        ended = _call(api, live_token, "log_decision", _decision(second))
        assert ended.status_code == 401


def test_a_stopped_session_cannot_get_a_token(tmp_path: Path) -> None:
    api, _ = _client(tmp_path)
    with api:
        agent_id = _start(api)
        assert api.post(f"{API}/{agent_id}/stop", json={"close": False}).status_code == 200
        response = api.post(f"{API}/{agent_id}/tokens", headers=AUTH)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "agent_stopped"


def test_an_unknown_token_is_refused(tmp_path: Path) -> None:
    api, _ = _client(tmp_path)
    with api:
        agent_id = _start(api)
        response = _call(api, "ptk_not-a-real-token", "log_decision", _decision(agent_id))
        assert response.status_code == 401


@pytest.mark.parametrize("bad", ["", "   "])
def test_an_empty_bearer_is_not_a_token(tmp_path: Path, bad: str) -> None:
    api, _ = _client(tmp_path)
    with api:
        response = api.get(API, headers={"authorization": f"Bearer {bad}"})
        assert response.status_code == 200


def _decision(agent_id: str) -> dict[str, Any]:
    return {"agent_id": agent_id, "action": "hold", "reasoning": "Waiting for the next close."}
