"""F13 host and origin checks (AC2, AC3), the admin token (AC4) and the MCP mount."""

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.adapters.inbound.rest import security
from papertrading.adapters.outbound.admin_token import load_or_create_admin_token
from papertrading.main import build_mcp_server, build_tools, create_app
from papertrading.services import Services

MCP_INIT: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}
MCP_HEADERS = {"accept": "application/json, text/event-stream"}
GOOD_HOSTS = ["127.0.0.1:8710", "localhost:8710", "localhost", "[::1]:8710", "[::1]"]
BAD_HOSTS = ["evil.com", "127.0.0.1.evil.com", "192.168.1.5:8710", "evil.com:8710"]


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    services = make_services(tmp_path / "db.sqlite")
    with TestClient(create_app(services), base_url=BASE_URL) as test_client:
        yield test_client


def _mcp(client: TestClient, headers: dict[str, str] | None = None) -> Any:
    merged = {**MCP_HEADERS, **(headers or {})}
    return client.post("/mcp/", json=MCP_INIT, headers=merged)


@pytest.mark.parametrize("host", BAD_HOSTS)
def test_bad_host_is_421_on_rest(client: TestClient, host: str) -> None:
    response = client.get("/health", headers={"host": host})
    assert response.status_code == 421
    assert response.json()["error"]["code"] == "host_not_allowed"


@pytest.mark.parametrize("host", BAD_HOSTS)
def test_bad_host_is_421_on_mcp(client: TestClient, host: str) -> None:
    assert _mcp(client, {"host": host}).status_code == 421


@pytest.mark.parametrize("host", GOOD_HOSTS)
def test_local_hosts_with_any_port_pass(client: TestClient, host: str) -> None:
    assert client.get("/health", headers={"host": host}).status_code == 200


def test_mcp_works_from_the_local_host(client: TestClient) -> None:
    response = _mcp(client)
    assert response.status_code == 200
    assert "result" in response.json()


def test_allowed_hosts_setting_needs_a_session_token_on_rest_and_mcp(tmp_path: Path) -> None:
    """F36: an allowed host passes the host check only with a session token (see test_f36_hosts)."""
    services = make_services(tmp_path / "db.sqlite", allowed_hosts=["box.local"])
    with TestClient(create_app(services), base_url=BASE_URL) as test_client:
        for response in (
            test_client.get("/health", headers={"host": "box.local:8710"}),
            _mcp(test_client, {"host": "box.local:8710"}),
        ):
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "token_required"
        assert test_client.get("/health", headers={"host": "other.local"}).status_code == 421


def test_mcp_sdk_check_is_consistent_with_ours(tmp_path: Path) -> None:
    services = make_services(tmp_path / "db.sqlite", allowed_hosts=["box.local"])
    with TestClient(create_app(services), base_url=BASE_URL) as test_client:
        response = _mcp(test_client, {"host": "box.local"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "token_required"


@pytest.mark.parametrize(
    "origin", ["http://evil.com", "https://evil.com", "null", "http://x@evil.com"]
)
def test_foreign_origin_is_403(client: TestClient, origin: str) -> None:
    headers = {"origin": origin}
    assert client.get("/api/guide", headers=headers).status_code == 403
    post = client.post("/api/strategies/validate", headers=headers, json={})
    assert post.status_code == 403
    assert post.json()["error"]["code"] == "origin_not_allowed"
    assert _mcp(client, headers).status_code == 403


def test_local_origin_passes(client: TestClient) -> None:
    for origin in ("http://localhost:8710", "http://127.0.0.1:8710", "http://[::1]:9000"):
        assert client.get("/api/guide", headers={"origin": origin}).status_code == 200
    assert _mcp(client, {"origin": "http://localhost:8710"}).status_code == 200


def test_request_without_origin_passes(client: TestClient) -> None:
    assert client.get("/api/guide").status_code == 200


def test_no_cors_headers_are_ever_sent(client: TestClient) -> None:
    origins = ["http://evil.com", "http://localhost:8710", None]
    for origin in origins:
        headers = {"origin": origin} if origin else {}
        responses = [
            client.get("/api/guide", headers=headers),
            client.get("/health", headers=headers),
            client.options(
                "/api/guide", headers={**headers, "access-control-request-method": "GET"}
            ),
        ]
        for response in responses:
            assert "access-control-allow-origin" not in response.headers


def test_admin_routes_without_a_token_are_401(client: TestClient) -> None:
    response = client.put("/api/settings/holdout", json={"holdout_pct": 20})
    assert response.status_code == 401
    error = response.json()["error"]
    assert error["code"] == "admin_required"
    assert error["hint"] == "open the link printed at startup, in the browser"
    assert client.post("/api/settings/attempts/reset").status_code == 401


def test_admin_routes_with_a_wrong_token_are_401(client: TestClient) -> None:
    headers = {"authorization": "Bearer nope"}
    assert (
        client.put("/api/settings/holdout", json={"holdout_pct": 20}, headers=headers).status_code
        == 401
    )
    client.cookies.set("pt_admin", "also-wrong")
    assert client.post("/api/settings/attempts/reset").status_code == 401


def test_bearer_token_unlocks_the_admin_routes(client: TestClient) -> None:
    headers = {"authorization": f"Bearer {ADMIN_TOKEN}"}
    response = client.put("/api/settings/holdout", json={"holdout_pct": 20}, headers=headers)
    assert response.status_code == 200
    assert response.json()["holdout_pct"] == 20.0
    reset = client.post("/api/settings/attempts/reset", headers=headers)
    assert reset.status_code == 200
    assert reset.json()["attempts_epoch"] == 2


def test_open_link_sets_a_strict_http_only_cookie_and_unlocks(client: TestClient) -> None:
    response = client.get(f"/?token={ADMIN_TOKEN}", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"].lower()
    assert "pt_admin=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert client.put("/api/settings/holdout", json={"holdout_pct": 15}).status_code == 200


def test_open_link_with_a_wrong_token_is_401(client: TestClient) -> None:
    response = client.get("/?token=wrong", follow_redirects=False)
    # API only: 401. With the web app built (F18): back to the shell, marked invalid, no cookie.
    assert (response.status_code, response.headers.get("location")) in (
        (401, None),
        (303, "/?admin=invalid"),
    )
    assert "set-cookie" not in response.headers


def test_root_page_does_not_show_the_token(tmp_path: Path) -> None:
    services = make_services(tmp_path / "db.sqlite")
    app = create_app(services, web_dist=tmp_path / "no-web")
    with TestClient(app, base_url=BASE_URL) as root_client:
        response = root_client.get("/")
    assert response.status_code == 200
    assert ADMIN_TOKEN not in response.text
    assert "/api/docs" in response.text


def test_responses_never_contain_the_token(client: TestClient) -> None:
    client.get("/api/settings")
    bodies = [
        client.get("/api/settings").text,
        client.put("/api/settings/holdout", json={"holdout_pct": 1}).text,
        client.get("/api/openapi.json").text,
    ]
    assert all(ADMIN_TOKEN not in body for body in bodies)


def test_comparison_uses_hmac_compare_digest(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real = security.hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(security.hmac, "compare_digest", spy)
    client.put(
        "/api/settings/holdout",
        json={"holdout_pct": 5},
        headers={"authorization": f"Bearer {ADMIN_TOKEN}"},
    )
    assert calls


def test_no_mcp_tool_reaches_the_person_only_settings(services: Services) -> None:
    async def names() -> set[str]:
        server = build_mcp_server(build_tools(services))
        async with create_connected_server_and_client_session(server) as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    found = asyncio.run(names())
    assert not {name for name in found if "setting" in name or "holdout_pct" in name}
    assert "reset_attempts" not in found


def test_admin_token_file_is_reused_across_restarts(tmp_path: Path) -> None:
    first = load_or_create_admin_token(tmp_path)
    second = load_or_create_admin_token(tmp_path)
    assert first == second
    assert len(first) >= 43
    assert (tmp_path / "admin_token").read_text(encoding="utf-8").strip() == first


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes only")
def test_admin_token_file_is_mode_600(tmp_path: Path) -> None:
    load_or_create_admin_token(tmp_path)
    assert (tmp_path / "admin_token").stat().st_mode & 0o777 == 0o600


def test_startup_logs_one_open_the_app_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    services = make_services(tmp_path / "db.sqlite")
    url = f"http://127.0.0.1:8710/?token={ADMIN_TOKEN}"
    services = Services(**{**services.__dict__, "open_url": url})
    with (
        caplog.at_level("INFO", logger="papertrading"),
        TestClient(create_app(services), base_url=BASE_URL),
    ):
        pass
    lines = [r.getMessage() for r in caplog.records if ADMIN_TOKEN in r.getMessage()]
    assert lines == [f"Open the app: {url}"]


def test_access_log_redacts_the_token_in_the_path() -> None:
    import logging

    from papertrading.__main__ import _RedactToken

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5", "GET", f"/?token={ADMIN_TOKEN}", "1.1", 303),
        None,
    )
    assert _RedactToken().filter(record)
    assert ADMIN_TOKEN not in record.getMessage()
    assert "token=[redacted]" in record.getMessage()
