"""F35 REST: pause-all pauses every running session with reason person, needs the admin token, and
reports the count (AC4)."""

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


def test_pause_all_needs_the_admin_token(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        api.post(API, json={"symbols": [SYMBOL], "quote": "200"})
        assert api.post(f"{API}/pause-all").status_code == 401


def test_pause_all_pauses_each_running_session_and_counts_them(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        first = api.post(API, json={"symbols": [SYMBOL], "quote": "100"}).json()["agent_id"]
        stopped = api.post(API, json={"symbols": [SYMBOL], "quote": "100"}).json()["agent_id"]
        api.post(f"{API}/{stopped}/stop", json={"close": False})

        response = api.post(f"{API}/pause-all", headers=AUTH)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["paused"] == 1
        assert body["agents"] == [first]
        view = api.get(f"{API}/{first}").json()
        assert view["status"] == "paused"
        assert view["pause_reason"] == "person"
        assert api.get(f"{API}/{stopped}").json()["status"] == "stopped"

        again = api.post(f"{API}/pause-all", headers=AUTH).json()
        assert again["paused"] == 0


def test_log_decision_returns_the_id_the_journal_stores(tmp_path: Path) -> None:
    api = client_for(tmp_path)
    with api:
        agent = api.post(API, json={"symbols": [SYMBOL], "quote": "100"}).json()["agent_id"]
        posted = api.post(
            f"{API}/{agent}/decisions",
            json={"action": "hold", "reasoning": "id check", "confidence": "0.5"},
        )
        assert posted.status_code == 200, posted.text
        journal = api.get(f"{API}/{agent}/journal").json()
        assert posted.json()["decision_id"] > 0
        assert posted.json()["decision_id"] == journal[0]["decision_id"]
