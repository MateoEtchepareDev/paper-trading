"""F31 tester REST: host and origin checks on the /api/agents routes, admin-only routes, and the
reasoning limit on the decision journal."""

import asyncio
import dataclasses
from pathlib import Path

from application.f31_support import SYMBOL, build
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.main import create_app

AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}
API = "/api/agents"
FOREIGN_HOST = {"host": "evil.example"}
FOREIGN_ORIGIN = {"origin": "https://evil.example"}


def client_for(tmp_path: Path) -> TestClient:
    harness = asyncio.run(build(tmp_path))
    services = dataclasses.replace(make_services(tmp_path / "rest.sqlite"), agents=harness.agents)
    return TestClient(create_app(services), base_url=BASE_URL)


def start(api: TestClient) -> str:
    created = api.post(API, json={"symbols": [SYMBOL], "quote": "200", "timeframe": "1m"})
    assert created.status_code == 200, created.text
    return str(created.json()["agent_id"])


def test_a_foreign_host_is_421_on_every_agent_route(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent_id = start(api)
        checks = [
            api.get(API, headers=FOREIGN_HOST),
            api.post(API, json={"symbols": [SYMBOL], "quote": "10"}, headers=FOREIGN_HOST),
            api.get(f"{API}/{agent_id}", headers=FOREIGN_HOST),
            api.get(f"{API}/{agent_id}/journal", headers=FOREIGN_HOST),
            api.post(f"{API}/{agent_id}/stop", json={"close": False}, headers=FOREIGN_HOST),
            api.post(f"{API}/{agent_id}/pause", headers=FOREIGN_HOST),
            api.post(
                f"{API}/{agent_id}/decisions",
                json={"action": "hold", "reasoning": "x"},
                headers=FOREIGN_HOST,
            ),
            api.put(
                f"{API}/{agent_id}/limits",
                json={"limits": {"max_order_pct": "40"}},
                headers={**AUTH, **FOREIGN_HOST},
            ),
        ]
        assert [c.status_code for c in checks] == [421] * len(checks)
        # The refused start did not create a second session.
        assert len(api.get(API).json()) == 1


def test_a_foreign_origin_is_403_on_agent_routes(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent_id = start(api)
        assert api.get(API, headers=FOREIGN_ORIGIN).status_code == 403
        assert api.get(f"{API}/{agent_id}", headers=FOREIGN_ORIGIN).status_code == 403
        assert (
            api.post(
                API, json={"symbols": [SYMBOL], "quote": "10"}, headers=FOREIGN_ORIGIN
            ).status_code
            == 403
        )
        assert len(api.get(API).json()) == 1


def test_loosening_and_max_agents_need_the_admin_token(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent_id = start(api)
        body = {"limits": {"max_order_pct": "40"}}
        assert api.put(f"{API}/{agent_id}/limits", json=body).status_code == 401
        wrong = {"authorization": "Bearer " + "x" * 43}
        assert api.put(f"{API}/{agent_id}/limits", json=body, headers=wrong).status_code == 401
        assert api.put("/api/settings/max-agents", json={"max_agents": 3}).status_code == 401
        ok = api.put(f"{API}/{agent_id}/limits", json=body, headers=AUTH)
        assert ok.status_code == 200, ok.text
        assert ok.json()["limits"]["max_order_pct"] == "40"


def test_stop_pause_and_resume_need_no_token(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent_id = start(api)
        assert api.post(f"{API}/{agent_id}/pause").status_code == 200
        assert api.post(f"{API}/{agent_id}/resume").status_code == 200
        assert api.post(f"{API}/{agent_id}/stop", json={"close": False}).status_code == 200


def test_a_decision_with_601_characters_of_reasoning_is_refused_with_a_hint(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent_id = start(api)
        response = api.post(
            f"{API}/{agent_id}/decisions",
            json={"action": "hold", "reasoning": "r" * 601},
        )
        assert 400 <= response.status_code < 500, response.text
        assert "600" in response.text
        assert "hint" in response.text.lower()
        assert api.get(f"{API}/{agent_id}/journal").json() == []


def test_agent_errors_are_client_errors_not_server_errors(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent_id = start(api)
        resume_running = api.post(f"{API}/{agent_id}/resume")  # agent_not_paused
        cap = api.put("/api/settings/max-agents", json={"max_agents": 1}, headers=AUTH)
        over_cap = api.post(API, json={"symbols": [SYMBOL], "quote": "10"})  # agents_limit
        assert api.post(f"{API}/{agent_id}/stop", json={"close": False}).status_code == 200
        after_stop = api.post(
            f"{API}/{agent_id}/decisions", json={"action": "hold", "reasoning": "x"}
        )
        statuses = {
            "resume running": (resume_running.status_code, "agent_not_paused"),
            "over max_agents": (over_cap.status_code, "agents_limit"),
            "decision after stop": (after_stop.status_code, "agent_stopped"),
        }
        assert cap.status_code == 200
        server_errors = {name: v for name, v in statuses.items() if v[0] >= 500}
        assert not server_errors, server_errors
