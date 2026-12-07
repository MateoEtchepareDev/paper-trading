"""F18 tester checks: the built app next to the API, reserved paths and encoded traversal."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.main import create_app

INDEX = "<!doctype html><title>app</title><div id=root></div>"
SECRET = "top-secret-contents"


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX, encoding="utf-8")
    (dist / "assets" / "index-abc123.js").write_text("1", encoding="utf-8")
    (tmp_path / "secret.txt").write_text(SECRET, encoding="utf-8")
    services = make_services(tmp_path / "db.sqlite")
    with TestClient(create_app(services, web_dist=dist), base_url=BASE_URL) as client:
        yield client, tmp_path


def test_unknown_api_path_is_json_404(setup: tuple[TestClient, Path]) -> None:
    client, _ = setup
    for path in ("/api/unknown", "/api"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.headers["content-type"].startswith("application/json"), path
        assert "<!doctype" not in response.text.lower(), path


def test_encoded_traversal_never_reads_outside_dist(setup: tuple[TestClient, Path]) -> None:
    client, _ = setup
    for path in (
        "/assets/%2e%2e%2f%2e%2e%2fsecret.txt",
        "/assets/..%5c..%5csecret.txt",
        "/%2e%2e%2fsecret.txt",
        "/%2e%2e/%2e%2e/secret.txt",
    ):
        response = client.get(path)
        assert SECRET not in response.text, path


def test_mcp_and_health_are_not_the_app(setup: tuple[TestClient, Path]) -> None:
    client, _ = setup
    mcp = client.get("/mcp/")
    assert "text/html" not in mcp.headers.get("content-type", "")
    assert INDEX not in mcp.text
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
