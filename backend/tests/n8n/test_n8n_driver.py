"""F36 AC3: the example n8n workflow drives an external agent session for 10 minutes.

Run with: uv run pytest -m n8n -q -s backend/tests/n8n
Needs Docker. Starts the container pt-n8n (examples/n8n/docker-compose.yml) with its volume
pt-n8n-data, imports the workflow and two credentials with the n8n CLI, runs the app on the offline
test market, and points the workflow at a scripted OpenAI-compatible server (no real model).
Teardown removes that container and volume by name, even when the test fails.
"""

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from n8n.fake_model import FakeModelServer

pytestmark = [pytest.mark.n8n]

REPO = Path(__file__).resolve().parents[3]
EXAMPLE = REPO / "examples" / "n8n"
COMPOSE = EXAMPLE / "docker-compose.yml"
WORKFLOW = EXAMPLE / "agent-driver.json"
CONTAINER = "pt-n8n"
VOLUME = "pt-n8n-data"
PROJECT = "pt-n8n"
WORKFLOW_ID = "ptAgentDriver01"
N8N_URL = "http://127.0.0.1:5679"
WEBHOOK_PATH = "/webhook/pt-agent-wake"
SYMBOL = "BTCUSDT"
# Real-model mode (F36 AC4): set N8N_REAL_MODEL_URL to an OpenAI-compatible /v1 URL on the LAN,
# e.g. http://10.1.1.52:11434/v1. No fake server is started; the run lasts 30 minutes by default.
REAL_MODEL_URL = os.environ.get("N8N_REAL_MODEL_URL", "").strip()
REAL_MODEL = os.environ.get("N8N_REAL_MODEL", "qwen3.5:27b").strip() or "qwen3.5:27b"
REAL_MODE = bool(REAL_MODEL_URL)
RUN_SECONDS = int(os.environ.get("N8N_TEST_SECONDS", "1800" if REAL_MODE else "600"))
MIN_DECISIONS = 5
WAKE_KINDS = ["risk_stop", "run_failed", "gap", "price_alert", "live_fill", "agent_wake"]


@dataclass
class App:
    base: str
    port: int
    admin: str
    process: "subprocess.Popen[bytes]"


@dataclass
class Stack:
    app: App
    agent_id: str
    model: FakeModelServer | None


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=check, encoding="utf-8"
    )


def _names(kind: str) -> list[str]:
    if kind == "volume":
        listing = _docker("volume", "ls", "--format", "{{.Name}}", check=False)
    else:
        listing = _docker("ps", "-a", "--format", "{{.Names}}", check=False)
    return listing.stdout.split()


def teardown_stack() -> None:
    """Remove this test's container and volume, by their exact names, and nothing else."""
    _docker("compose", "-f", str(COMPOSE), "-p", PROJECT, "down", "-v", check=False)
    if CONTAINER in _names("container"):
        _docker("rm", "-f", CONTAINER, check=False)
    if VOLUME in _names("volume"):
        _docker("volume", "rm", "-f", VOLUME, check=False)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait(check: Any, what: str, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(1)
    raise AssertionError(f"{what} did not happen within {seconds} s")


def _n8n_healthy() -> bool:
    try:
        return httpx.get(f"{N8N_URL}/healthz", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def _webhook_ready() -> bool:
    """A payload with no session id stops at the If node, so no model is called."""
    try:
        reply = httpx.post(
            f"{N8N_URL}{WEBHOOK_PATH}", json={"text": "probe", "event": {"source": ""}}, timeout=5
        )
    except httpx.HTTPError:
        return False
    return reply.status_code == 200


def _cli(*args: str) -> None:
    _docker("exec", CONTAINER, "n8n", *args)


def _start_app(data_dir: Path, port: int) -> App:
    env = dict(os.environ)
    env.update(
        {
            "PT_HOST": "127.0.0.1",
            "PT_PORT": str(port),
            "PT_DATA_DIR": str(data_dir),
            "PT_FAKE_MARKET": "true",
            "PT_ALLOWED_HOSTS": "host.docker.internal",
        }
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "papertrading.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    _wait(lambda: _app_healthy(base, process), "the app", 120)
    admin = (data_dir / "admin_token").read_text(encoding="utf-8").strip()
    return App(base, port, admin, process)


def _app_healthy(base: str, process: "subprocess.Popen[bytes]") -> bool:
    if process.poll() is not None:
        raise AssertionError(f"the app exited with {process.returncode}")
    try:
        return httpx.get(f"{base}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    key = secrets.token_hex(16)
    teardown_stack()
    model: FakeModelServer | None = None if REAL_MODE else FakeModelServer(free_port(), key)
    app: App | None = None
    try:
        _docker("compose", "-f", str(COMPOSE), "-p", PROJECT, "up", "-d")
        _wait(_n8n_healthy, "the n8n container", 180)
        if model is not None:
            model.start()
            model_url = f"http://host.docker.internal:{model.port}/v1"
        else:
            model_url = REAL_MODEL_URL
        app = _start_app(tmp_path / "data", free_port())
        agent_id = _start_session(app)
        _configure(tmp_path, app, agent_id, key, model_url)
        _connect(app, agent_id)
        yield Stack(app, agent_id, model)
    finally:
        if app is not None:
            app.process.terminate()
            app.process.wait(timeout=30)
        if model is not None:
            model.stop()
        teardown_stack()


def _start_session(app: App) -> str:
    """A session on the offline market. It starts paused, so no wake is sent before n8n is ready;
    the person resumes it after the webhook is set (see _connect)."""
    with httpx.Client(base_url=app.base, timeout=30) as http:
        started = http.post(
            "/api/agents",
            json={
                "symbols": [SYMBOL],
                "quote": "200",
                "timeframe": "1m",
                "driver": "external",
                "instructions": "Trade BTCUSDT on the close only. Hold unless the setup is clear.",
            },
        )
        assert started.status_code == 200, started.text
        agent_id = str(started.json()["agent_id"])
        paused = http.post(f"/api/agents/{agent_id}/pause")
        assert paused.status_code == 200, paused.text
    return agent_id


def _connect(app: App, agent_id: str) -> None:
    """The app's webhook to n8n and the notify rule that includes agent_wake; then resume."""
    admin = {"authorization": f"Bearer {app.admin}"}
    with httpx.Client(base_url=app.base, timeout=30) as http:
        hook = http.put(
            "/api/settings/webhook", headers=admin, json={"url": f"{N8N_URL}{WEBHOOK_PATH}"}
        )
        assert hook.status_code == 200, hook.text
        rule = http.put("/api/alerts/notify", json={"kinds": WAKE_KINDS, "min_severity": "info"})
        assert rule.status_code == 200, rule.text
        resumed = http.post(f"/api/agents/{agent_id}/resume")
        assert resumed.status_code == 200, resumed.text


def _configure(tmp_path: Path, app: App, agent_id: str, key: str, model_url: str) -> None:
    """Issue the session token, then import the credentials and the workflow into n8n.
    The model is the fake server (host.docker.internal) or the real URL in real-model mode."""
    with httpx.Client(base_url=app.base, timeout=30) as http:
        issued = http.post(
            f"/api/agents/{agent_id}/tokens",
            headers={"authorization": f"Bearer {app.admin}"},
        )
        assert issued.status_code == 200, issued.text
        token = str(issued.json()["token"])
    creds = [
        {
            "id": "ptModelCredential",
            "name": "Paper trading model",
            "type": "openAiApi",
            "data": {"apiKey": key, "url": model_url},
        },
        {
            "id": "ptSessionToken",
            "name": "Paper trading session token",
            "type": "httpBearerAuth",
            "data": {"token": token},
        },
    ]
    flow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    for node in flow["nodes"]:
        if node["name"] == "Paper trading tools":
            node["parameters"]["endpointUrl"] = f"http://host.docker.internal:{app.port}/mcp/"
        if node["name"] == "From schedule":
            node["parameters"]["assignments"]["assignments"][0]["value"] = agent_id
        if REAL_MODE and node["name"] == "Chat model":
            node["parameters"]["model"]["value"] = REAL_MODEL
    creds_file = tmp_path / "credentials.json"
    flow_file = tmp_path / "agent-driver.json"
    creds_file.write_text(json.dumps(creds), encoding="utf-8")
    flow_file.write_text(json.dumps(flow), encoding="utf-8")
    _docker("cp", str(creds_file), f"{CONTAINER}:/tmp/creds.json")
    _docker("cp", str(flow_file), f"{CONTAINER}:/tmp/agent-driver.json")
    _cli("import:credentials", "--input=/tmp/creds.json")
    _cli("import:workflow", "--input=/tmp/agent-driver.json")
    _cli("update:workflow", f"--id={WORKFLOW_ID}", "--active=true")
    _cli("publish:workflow", f"--id={WORKFLOW_ID}")
    _docker("restart", CONTAINER)
    _wait(_n8n_healthy, "the n8n container after restart", 180)
    _wait(_webhook_ready, "the n8n webhook", 60)


def _journal(stack: Stack) -> list[dict[str, Any]]:
    with httpx.Client(base_url=stack.app.base, timeout=30) as http:
        reply = http.get(f"/api/agents/{stack.agent_id}/journal", params={"limit": 200})
        assert reply.status_code == 200, reply.text
        rows: list[dict[str, Any]] = reply.json()
        return rows


def _session(stack: Stack) -> dict[str, Any]:
    with httpx.Client(base_url=stack.app.base, timeout=30) as http:
        reply = http.get(f"/api/agents/{stack.agent_id}")
        assert reply.status_code == 200, reply.text
        body: dict[str, Any] = reply.json()
        return body


def _feed_counts(stack: Stack) -> dict[str, int]:
    """Count the app's feed events by kind (agent_wake, webhook_failed and the rest)."""
    counts: dict[str, int] = {}
    since = 0
    with httpx.Client(base_url=stack.app.base, timeout=30) as http:
        for _ in range(200):
            reply = http.get("/api/events", params={"since_id": since, "limit": 100})
            if reply.status_code != 200:
                return {"error": reply.status_code}
            body = reply.json()
            for event in body["events"]:
                counts[event["kind"]] = counts.get(event["kind"], 0) + 1
            if not body["events"] or body["next_since_id"] == since:
                break
            since = body["next_since_id"]
    return counts


N8N_EXECUTIONS_JS = (
    "const s=require('/usr/local/lib/node_modules/n8n/node_modules/sqlite3');"
    "const db=new s.Database('/home/node/.n8n/database.sqlite',s.OPEN_READONLY);"
    "db.all('SELECT status, COUNT(*) AS n FROM execution_entity GROUP BY status',"
    "(e,r)=>console.log(e?'error '+e.message:JSON.stringify(r)));"
)


def _n8n_executions() -> str:
    """Execution counts by status, read from n8n's database in the pt-n8n container."""
    reply = _docker("exec", CONTAINER, "node", "-e", N8N_EXECUTIONS_JS, check=False)
    return (reply.stdout + reply.stderr).strip()[-300:] or f"exit {reply.returncode}"


def _print_decisions(decisions: list[dict[str, Any]]) -> None:
    """One line per journal decision, oldest first: time (UTC), action, short reason."""
    print("\nF36 AC4 decisions (UTC time, action, reason):")
    for row in sorted(decisions, key=lambda r: int(r["time"])):
        when = datetime.fromtimestamp(int(row["time"]) / 1000, tz=UTC)
        reason = " ".join(str(row.get("reasoning", "")).split())[:120]
        print(f"  {when:%Y-%m-%d %H:%M:%S} {row.get('action', '')} {reason}")


def _limit_refusals(decisions: list[dict[str, Any]]) -> list[str]:
    """Refusals the app gave for a limit or the risk stop, across the decisions."""
    found: list[str] = []
    for row in decisions:
        for refusal in row.get("refusals", []):
            code = str(refusal.get("code", ""))
            if code.startswith(("limit", "risk")):
                found.append(code)
    return found


def test_the_example_workflow_drives_a_session_for_ten_minutes(stack: Stack) -> None:
    deadline = time.monotonic() + RUN_SECONDS
    while time.monotonic() < deadline:
        time.sleep(10)
    decisions = _journal(stack)
    session = _session(stack)
    logs = _docker("logs", CONTAINER, check=False)
    feed = _feed_counts(stack)
    executions = _n8n_executions()
    if stack.model is None:
        # Real-model mode (AC4): the wakes come from the Schedule node every 5 minutes.
        _print_decisions(decisions)
        summary = (
            f"real model {REAL_MODEL} at {REAL_MODEL_URL}: {len(decisions)} decisions, "
            f"session {session['status']}; app feed events by kind {feed}; "
            f"n8n executions by status {executions}"
        )
        print(f"\nF36 AC4: {summary}")
        refusals = _limit_refusals(decisions)
        assert len(decisions) >= 1, summary
        assert "Session not found" not in logs.stdout + logs.stderr, summary
        assert not refusals, f"limit refusals {refusals}; {summary}"
        assert session["status"] in ("running", "paused"), summary
        return
    script = stack.model.script
    summary = (
        f"{len(decisions)} decisions, {len(script.calls)} tool calls, "
        f"{script.session_errors} 'Session not found', model wakes {script.wakes}, "
        f"session {session['status']}; app feed events by kind {feed}; "
        f"n8n executions by status {executions}"
    )
    print(f"\nF36 e2e: {summary}")
    assert len(decisions) >= MIN_DECISIONS, summary
    assert script.session_errors == 0, summary
    assert "Session not found" not in logs.stdout + logs.stderr, summary
    assert session["status"] in ("running", "paused"), summary
