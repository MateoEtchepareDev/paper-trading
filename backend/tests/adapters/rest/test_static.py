"""The built web app: SPA fallback, cache headers, reserved paths, the host and origin guard, and
the admin flag in the settings response. Uses a temporary dist folder, so no build is needed."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.main import create_app

INDEX = "<!doctype html><title>app</title><div id=root></div>"
ASSET = "console.log('hashed')"


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    folder = tmp_path / "dist"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text(INDEX, encoding="utf-8")
    (folder / "assets" / "index-abc123.js").write_text(ASSET, encoding="utf-8")
    (folder / "favicon.svg").write_text("<svg></svg>", encoding="utf-8")
    return folder


def _client(tmp_path: Path, web_dist: Path | None) -> TestClient:
    services = make_services(tmp_path / "db.sqlite")
    return TestClient(create_app(services, web_dist=web_dist), base_url=BASE_URL)


@pytest.fixture
def web(tmp_path: Path, dist: Path) -> Iterator[TestClient]:
    with _client(tmp_path, dist) as client:
        yield client


def test_root_serves_index_without_cache(web: TestClient) -> None:
    response = web.get("/")
    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("page", ["/markets", "/spot", "/settings", "/runs/abc"])
def test_deep_links_fall_back_to_index(web: TestClient, page: str) -> None:
    response = web.get(page)
    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["cache-control"] == "no-store"


def test_hashed_asset_is_immutable(web: TestClient) -> None:
    response = web.get("/assets/index-abc123.js")
    assert response.status_code == 200
    assert response.text == ASSET
    assert "immutable" in response.headers["cache-control"]
    assert "max-age=31536000" in response.headers["cache-control"]


def test_root_file_is_served_without_long_cache(web: TestClient) -> None:
    response = web.get("/favicon.svg")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_missing_asset_is_404_not_index(web: TestClient) -> None:
    response = web.get("/assets/missing.js")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("path", ["/api/nope", "/mcp/nope", "/health/nope"])
def test_reserved_paths_are_never_the_app(web: TestClient, path: str) -> None:
    response = web.get(path)
    assert response.status_code == 404
    assert response.text != INDEX


def test_api_still_answers_json(web: TestClient) -> None:
    response = web.get("/api/settings")
    assert response.status_code == 200
    assert response.json()["admin"] is False
    assert web.get("/health").json()["status"] == "ok"


def test_path_traversal_does_not_leave_the_dist(tmp_path: Path, dist: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    with _client(tmp_path, dist) as client:
        response = client.get("/..%2Fsecret.txt")
        assert response.status_code == 200
        assert response.text == INDEX
        assert client.get("/assets/..%2F..%2Fsecret.txt").status_code == 404


def test_bad_host_and_origin_are_refused_on_app_routes(web: TestClient) -> None:
    assert web.get("/spot", headers={"host": "evil.com"}).status_code == 421
    assert web.get("/spot", headers={"origin": "https://evil.com"}).status_code == 403
    assert web.get("/assets/index-abc123.js", headers={"host": "evil.com"}).status_code == 421


def test_without_dist_the_app_is_api_only(tmp_path: Path) -> None:
    with _client(tmp_path, tmp_path / "no-such-dist") as client:
        assert client.get("/").text.startswith("<!doctype html><title>Paper trading</title>")
        assert client.get("/spot").status_code == 404
        assert client.get("/api/settings").status_code == 200


def test_dist_without_index_is_api_only(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with _client(tmp_path, empty) as client:
        assert client.get("/spot").status_code == 404


def test_startup_link_sets_cookie_and_admin_flag(web: TestClient) -> None:
    assert web.get("/api/settings").json()["admin"] is False
    redirect = web.get(f"/?token={ADMIN_TOKEN}", follow_redirects=False)
    assert redirect.status_code == 303
    assert "pt_admin" in redirect.headers["set-cookie"]
    settings = web.get("/api/settings")
    assert settings.json()["admin"] is True
    assert ADMIN_TOKEN not in settings.text


def test_bearer_token_does_not_set_admin_flag(web: TestClient) -> None:
    response = web.get("/api/settings", headers={"authorization": f"Bearer {ADMIN_TOKEN}"})
    assert response.json()["admin"] is False


def test_wrong_startup_link_opens_the_app_without_a_cookie(web: TestClient) -> None:
    response = web.get("/?token=wrong", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/?admin=invalid"
    assert "pt_admin" not in response.headers.get("set-cookie", "")
    assert web.get("/api/settings").json()["admin"] is False
