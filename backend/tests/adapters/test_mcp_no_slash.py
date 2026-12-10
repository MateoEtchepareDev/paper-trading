"""POST /mcp without a trailing slash reaches the Streamable HTTP endpoint, the same as /mcp/."""

from pathlib import Path

from adapters.rest.rest_support import BASE_URL, make_services
from fastapi.testclient import TestClient

from papertrading.main import create_app

MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def test_initialize_without_a_trailing_slash(tmp_path: Path) -> None:
    app = create_app(make_services(tmp_path / "db.sqlite"))
    with TestClient(app, base_url=BASE_URL) as api:
        response = api.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert response.status_code == 200
        assert response.json()["result"]["serverInfo"]["name"] == "paper-trading"


def test_initialize_with_a_trailing_slash_still_works(tmp_path: Path) -> None:
    app = create_app(make_services(tmp_path / "db.sqlite"))
    with TestClient(app, base_url=BASE_URL) as api:
        response = api.post("/mcp/", json=INITIALIZE, headers=MCP_HEADERS)
        assert response.status_code == 200
        assert response.json()["result"]["serverInfo"]["name"] == "paper-trading"
