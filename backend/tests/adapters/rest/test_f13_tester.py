"""F13 tester: attacker's view of host and origin checks, the admin token and error leaks.

Part A runs in-process. Part B starts the real server in a subprocess.
"""

import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services
from test_rest_api import RUN

from papertrading.adapters.inbound.rest import security
from papertrading.main import create_app

# Error text from the database or Python. Echoing the input back (e.g. "DROP TABLE" in a 404
# message) is JSON-escaped and not a leak, so it is not matched here.
SQL_OR_TRACE = re.compile(r"Traceback|sqlite|OperationalError|IntegrityError|File \"", re.I)
MCP_HEADERS = {"accept": "application/json, text/event-stream"}
MCP_INIT: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "tester", "version": "1"},
    },
}
ADMIN_PUT = {"holdout_pct": 25}


@pytest.fixture
def client(tmp_path: Path) -> Any:
    services = make_services(tmp_path / "db.sqlite")
    with TestClient(
        create_app(services), base_url=BASE_URL, raise_server_exceptions=False
    ) as test_client:
        yield test_client


def _no_leak(response: Any) -> None:
    assert response.status_code != 500, response.text
    assert not SQL_OR_TRACE.search(response.text), response.text[:300]


# ---------- A1 host tricks ----------

HOST_CASES = [
    ("LOCALHOST", 200),  # host names are case-insensitive
    ("localhost.", 421),  # trailing dot is not in the list
    ("127.0.0.1:8710@evil.com", 421),  # userinfo trick
    ("127.1", 421),  # short IPv4 form
    ("0.0.0.0", 421),
    ("[::ffff:127.0.0.1]", 421),  # IPv4-mapped IPv6
    ("", 421),  # empty Host
    ("a" * 5000 + ".com", 421),  # very long Host
]


@pytest.mark.parametrize(("host", "status"), HOST_CASES)
def test_host_tricks(client: TestClient, host: str, status: int) -> None:
    response = client.get("/health", headers={"host": host})
    assert response.status_code == status, f"{host!r} -> {response.status_code}"
    if status == 421:
        assert response.json()["error"]["code"] == "host_not_allowed"


@pytest.mark.parametrize("path", ["/api/guide", "/mcp/"])
def test_evil_host_on_rest_and_mcp(client: TestClient, path: str) -> None:
    if path == "/mcp/":
        response = client.post(path, json=MCP_INIT, headers={**MCP_HEADERS, "host": "evil.com"})
    else:
        response = client.get(path, headers={"host": "evil.com"})
    assert response.status_code == 421


def test_two_host_headers(client: TestClient) -> None:
    # Starlette reads the first Host. The second must not be trusted either way.
    response = client.get("/health", headers=[("host", "evil.com"), ("host", "127.0.0.1:8710")])
    print(f"two Host headers (evil first): {response.status_code}")
    assert response.status_code == 421
    response = client.get("/health", headers=[("host", "127.0.0.1:8710"), ("host", "evil.com")])
    print(f"two Host headers (local first): {response.status_code}")
    assert response.status_code in (200, 421)  # documented: first Host wins; reported if 200


# ---------- A2 origin tricks ----------

ORIGIN_CASES = [
    ("null", 403),
    ("http://localhost.evil.com", 403),
    ("http://127.0.0.1.nip.io", 403),
    ("https://localhost:8710", 200),
    ("file://", 403),
]


@pytest.mark.parametrize(("origin", "status"), ORIGIN_CASES)
def test_origin_tricks(client: TestClient, origin: str, status: int) -> None:
    response = client.get("/api/guide", headers={"origin": origin})
    assert response.status_code == status, f"{origin!r} -> {response.status_code}"
    assert "access-control-allow-origin" not in response.headers


def test_referer_only_request_is_not_blocked(client: TestClient) -> None:
    # Spec checks Origin only. Referer is reported, not required to be blocked.
    response = client.get("/api/guide", headers={"referer": "http://evil.com/page"})
    print(f"Referer-only from evil site: {response.status_code}")
    assert response.status_code == 200


@pytest.mark.parametrize("origin", ["http://evil.com", "null", "http://localhost.evil.com"])
def test_preflight_from_evil_origin_gets_no_allow_headers(client: TestClient, origin: str) -> None:
    response = client.options(
        "/api/runs",
        headers={
            "origin": origin,
            "access-control-request-method": "POST",
            "access-control-request-headers": "content-type,authorization",
        },
    )
    assert response.status_code != 200 or "access-control-allow-origin" not in response.headers
    assert not any(k.startswith("access-control-allow") for k in response.headers)


# ---------- A3 admin ----------


def test_token_in_query_does_not_authenticate_api(client: TestClient) -> None:
    response = client.put(f"/api/settings/holdout?token={ADMIN_TOKEN}", json=ADMIN_PUT)
    assert response.status_code == 401
    assert client.post(f"/api/settings/attempts/reset?token={ADMIN_TOKEN}").status_code == 401


def test_empty_bearer_is_401(client: TestClient) -> None:
    response = client.put(
        "/api/settings/holdout", json=ADMIN_PUT, headers={"authorization": "Bearer "}
    )
    assert response.status_code == 401
    response = client.put(
        "/api/settings/holdout", json=ADMIN_PUT, headers={"authorization": "Bearer"}
    )
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("header", "status"),
    [
        (f"Bearer  {ADMIN_TOKEN}", 200),  # extra space: tolerated
        (f" Bearer {ADMIN_TOKEN}", 401),
        (f"bearer {ADMIN_TOKEN}", 200),  # scheme is case-insensitive (RFC 7235)
        (f"Basic {ADMIN_TOKEN}", 401),
        (f"Bearer {ADMIN_TOKEN}x", 401),
        (f"Bearer {ADMIN_TOKEN[:-1]}", 401),
    ],
)
def test_bearer_variants(client: TestClient, header: str, status: int) -> None:
    response = client.put(
        "/api/settings/holdout", json=ADMIN_PUT, headers={"authorization": header}
    )
    assert response.status_code == status, f"{header[:12]!r} -> {response.status_code}"


def test_cookie_with_evil_origin_is_403_first(client: TestClient) -> None:
    response = client.put(
        "/api/settings/holdout",
        json=ADMIN_PUT,
        headers={"origin": "http://evil.com", "cookie": f"pt_admin={ADMIN_TOKEN}"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "origin_not_allowed"


def test_open_link_with_wrong_token_no_cookie(client: TestClient) -> None:
    response = client.get("/?token=wrong", follow_redirects=False)
    # API only: 401. With the web app built (F18): back to the shell, marked invalid, no cookie.
    assert (response.status_code, response.headers.get("location")) in (
        (401, None),
        (303, "/?admin=invalid"),
    )
    assert "set-cookie" not in response.headers
    assert "pt_admin" not in response.text


def test_open_link_with_empty_token_no_cookie(client: TestClient) -> None:
    response = client.get("/?token=", follow_redirects=False)
    # API only: 401. With the web app built (F18): back to the shell, marked invalid, no cookie.
    assert (response.status_code, response.headers.get("location")) in (
        (401, None),
        (303, "/?admin=invalid"),
    )
    assert "set-cookie" not in response.headers


def test_compare_digest_is_used_and_not_a_plain_compare() -> None:
    source = Path(security.__file__).read_text(encoding="utf-8")
    assert "hmac.compare_digest(" in source
    assert re.search(r"given\s*==|==\s*expected|expected\s*==", source) is None


# ---------- A4 errors ----------


def test_malformed_json_is_400(client: TestClient) -> None:
    response = client.post(
        "/api/strategies/validate",
        content=b'{"code": "x", ',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    _no_leak(response)


def test_ten_megabyte_body(client: TestClient) -> None:
    body = b'{"code": "' + b"a" * (10 * 1024 * 1024) + b'"}'
    response = client.post(
        "/api/strategies/validate",
        content=body,
        headers={"content-type": "application/json"},
    )
    print(f"10 MB body: {response.status_code}")
    _no_leak(response)
    assert response.status_code in (400, 413, 422)


def test_negative_offset_is_400(client: TestClient) -> None:
    response = client.get("/api/runs?offset=-1")
    print(f"offset=-1 on /api/runs: {response.status_code}")
    _no_leak(response)
    assert response.status_code == 400


def test_limit_100000_is_rejected(client: TestClient) -> None:
    response = client.get("/api/runs?limit=100000")
    print(f"limit=100000 on /api/runs: {response.status_code}")
    _no_leak(response)
    assert response.status_code == 400


def test_trades_limit_above_500_is_rejected(client: TestClient) -> None:
    run_id = client.post("/api/runs?wait=5", json=RUN).json()["run_id"]
    response = client.get(f"/api/runs/{run_id}/trades?limit=100000")
    print(f"limit=100000 on trades: {response.status_code}")
    _no_leak(response)
    assert response.status_code == 400
    assert client.get(f"/api/runs/{run_id}/trades?offset=-3").status_code == 400


def test_path_traversal_strategy_name(client: TestClient) -> None:
    body = {**RUN, "strategy": "../../etc", "code": None}
    response = client.post("/api/runs", json=body)
    print(f"strategy '../../etc': {response.status_code}")
    _no_leak(response)
    assert response.status_code in (400, 404)
    detail = client.get("/api/strategies/..%2F..%2Fetc/1")
    _no_leak(detail)
    assert detail.status_code in (400, 404)


def test_sql_in_run_id_is_404_not_500(client: TestClient) -> None:
    run_id = "r-'; DROP TABLE runs;--"
    response = client.get(f"/api/runs/{urllib.parse.quote(run_id, safe='')}")
    print(f"sql run id: {response.status_code}")
    _no_leak(response)
    assert response.status_code == 404
    listing = client.get("/api/runs")
    assert listing.status_code == 200  # table still exists
    compare = client.get(f"/api/runs/compare?ids={urllib.parse.quote(run_id, safe='')}")
    _no_leak(compare)


# ---------- Part B: real server ----------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_real_server_middleware_and_token(tmp_path: Path) -> None:
    port = _free_port()
    env = {
        **os.environ,
        "PT_DATA_DIR": str(tmp_path / "data"),
        "PT_PORT": str(port),
        "PT_HOST": "127.0.0.1",
    }
    backend = Path(__file__).resolve().parents[3]
    log_path = tmp_path / "server.log"
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "papertrading"],
            cwd=backend,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                if httpx.get(f"{base}/health", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        token_file = tmp_path / "data" / "admin_token"
        assert token_file.is_file(), "token file not created"
        token = token_file.read_text(encoding="utf-8").strip()

        with httpx.Client(base_url=base, timeout=10) as http:
            evil_host = http.get("/api/guide", headers={"host": "evil.com"})
            mcp_evil_host = http.post(
                "/mcp/", json=MCP_INIT, headers={**MCP_HEADERS, "host": "evil.com"}
            )
            evil_origin = http.post(
                "/api/strategies/validate", json={}, headers={"origin": "http://evil.com"}
            )
            print(
                f"real server: evil host /api/guide={evil_host.status_code}, "
                f"/mcp/={mcp_evil_host.status_code}, evil origin POST validate="
                f"{evil_origin.status_code}"
            )
            assert evil_host.status_code == 421
            assert mcp_evil_host.status_code == 421
            assert evil_origin.status_code == 403
            opened = http.get(f"/?token={token}", follow_redirects=False)
            assert opened.status_code == 303
            assert "pt_admin" in opened.headers.get("set-cookie", "")
            bearer = http.put(
                "/api/settings/holdout",
                json=ADMIN_PUT,
                headers={"authorization": f"Bearer {token}"},
            )
            print(f"real server: bearer holdout PUT={bearer.status_code}")
            assert bearer.status_code == 200
    finally:
        proc.terminate()
        proc.wait(timeout=15)

    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    lines_with_token = [line for line in log_text.splitlines() if token in line]
    assert len(lines_with_token) == 1, lines_with_token
    assert "Open the app: http://127.0.0.1:" in lines_with_token[0]
    assert "token=[redacted]" in log_text or "/?token=" not in log_text
    access = [line for line in log_text.splitlines() if "uvicorn" in line or "HTTP/1.1" in line]
    access = [line for line in access if "/?token" in line]
    print(f"access log lines with /?token: {access}")
    assert all(token not in line for line in access)
