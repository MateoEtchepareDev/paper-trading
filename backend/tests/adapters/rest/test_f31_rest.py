"""F31 REST: agent sessions over HTTP; the person's actions need no token, loosening and the
max_agents setting need the admin token (AC4, AC8)."""

import dataclasses
from pathlib import Path

from application.f31_support import SYMBOL, build
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.main import create_app

AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}
API = "/api/agents"


def client_for(tmp_path: Path) -> TestClient:
    import asyncio

    harness = asyncio.run(build(tmp_path))
    services = dataclasses.replace(make_services(tmp_path / "rest.sqlite"), agents=harness.agents)
    return TestClient(create_app(services), base_url=BASE_URL)


def test_start_read_journal_and_stop_over_http(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        created = api.post(API, json={"symbols": [SYMBOL], "quote": "200", "timeframe": "1m"})
        assert created.status_code == 200, created.text
        body = created.json()
        agent_id = body["agent_id"]
        assert body["status"] == "running"
        assert body["budget"] == "200"
        assert body["limits"]["max_order_pct"] == "30"

        listed = api.get(API)
        assert listed.status_code == 200
        assert agent_id in [row["agent_id"] for row in listed.json()]

        single = api.get(f"{API}/{agent_id}")
        assert single.status_code == 200
        assert single.json()["agent_id"] == agent_id

        journal = api.get(f"{API}/{agent_id}/journal")
        assert journal.status_code == 200
        assert journal.json() == []

        equity = api.get(f"{API}/{agent_id}/equity")
        assert equity.status_code == 200

        orders = api.get(f"{API}/{agent_id}/orders")
        assert orders.status_code == 200 and orders.json() == []

        stopped = api.post(f"{API}/{agent_id}/stop", json={"close": False})
        assert stopped.status_code == 200
        assert stopped.json()["agent"]["status"] == "stopped"
        assert stopped.json()["released"] == {"USDT": "200"}


def test_a_logged_decision_refuses_long_reasoning_with_a_hint(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent_id = api.post(API, json={"symbols": [SYMBOL], "quote": "200"}).json()["agent_id"]
        ok = api.post(
            f"{API}/{agent_id}/decisions", json={"action": "hold", "reasoning": "waiting"}
        )
        assert ok.status_code == 200
        assert ok.json()["action"] == "hold"
        too_long = api.post(
            f"{API}/{agent_id}/decisions", json={"action": "hold", "reasoning": "r" * 601}
        )
        assert too_long.status_code >= 400
        assert "600" in too_long.text


def test_loosening_and_the_max_agents_setting_need_the_admin_token(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent_id = api.post(API, json={"symbols": [SYMBOL], "quote": "200"}).json()["agent_id"]
        assert (
            api.put(
                f"{API}/{agent_id}/limits", json={"limits": {"max_order_pct": "50"}}
            ).status_code
            == 401
        )
        assert api.put("/api/settings/max-agents", json={"max_agents": 2}).status_code == 401

        loosened = api.put(
            f"{API}/{agent_id}/limits",
            json={"limits": {"max_order_pct": "50"}},
            headers=AUTH,
        )
        assert loosened.status_code == 200
        assert loosened.json()["limits"]["max_order_pct"] == "50"

        cap = api.put("/api/settings/max-agents", json={"max_agents": 2}, headers=AUTH)
        assert cap.status_code == 200
        assert cap.json() == {"max_agents": 2}


def test_an_unknown_agent_is_a_not_found_with_a_code(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        missing = api.get(f"{API}/A-00000000")
        assert missing.status_code >= 400
        error = missing.json()["error"]
        assert error["code"] == "agent_not_found"
        assert error["hint"]
