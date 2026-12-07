"""F09 tester, Docker: limits in the real sandbox container (memory, timeout) and a new session
after each. Uses the sandbox service over its Unix socket, through the app container."""

import base64
import json
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parents[3]
SOCKET = "/run/pt/sandbox.sock"
TESTER = ROOT / "sandbox" / "tests" / "strategies_tester"

PROBE = """
import asyncio, base64, json, sys, time
from papertrading.adapters.outbound.sandbox.client import SandboxClient, SandboxError
from pt_protocol.address import UnixAddress
from pt_protocol.messages import Candle

async def main():
    code = base64.b64decode(sys.argv[1]).decode()
    limits = json.loads(base64.b64decode(sys.argv[2]))
    client = SandboxClient(UnixAddress(sys.argv[3]))
    started = time.monotonic()
    try:
        await client.open("probe", code, {}, limits=limits)
        candle = Candle(t=0, o=1.0, h=1.0, l=1.0, c=1.0, v=1.0, portfolio={"cash": 1000.0})
        started = time.monotonic()
        orders = await client.send_candle(candle)
        elapsed = time.monotonic() - started
        print(json.dumps({"ok": True, "intents": orders.intents, "elapsed": elapsed}))
    except SandboxError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "line": exc.line, "hint": exc.hint,
                          "elapsed": time.monotonic() - started}))
    finally:
        await client.close()

asyncio.run(main())
"""


def _compose(*args: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _exec(service: str, *command: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return _compose("exec", "-T", service, *command, timeout=timeout)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _probe(code: str, limits: dict[str, object]) -> dict[str, Any]:
    result = _exec(
        "app",
        "python",
        "-c",
        PROBE,
        _b64(code),
        _b64(json.dumps(limits)),
        SOCKET,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def _wait_for_socket(timeout_s: int = 60) -> None:
    probe = f"import socket,sys;s=socket.socket(socket.AF_UNIX);s.connect('{SOCKET}');sys.exit(0)"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _exec("app", "python", "-c", probe).returncode == 0:
            return
        time.sleep(1)
    pytest.fail("sandbox socket never accepted a connection")


@pytest.fixture(scope="module")
def stack() -> Iterator[None]:
    try:
        up = _compose("up", "-d", "--build", timeout=900)
        assert up.returncode == 0, up.stderr
        _wait_for_socket()
        yield
    finally:
        _compose("down", "--remove-orphans", timeout=300)


def test_two_gb_allocation_is_strategy_memory_in_container(stack: None) -> None:
    code = (TESTER / "memory_2gb.py").read_text(encoding="utf-8")
    result = _probe(code, {})

    assert result["ok"] is False, result
    assert result["code"] == "strategy_memory", result
    marker = next(n for n, line in enumerate(code.splitlines(), 1) if "MARK_ALLOC" in line)
    assert result["line"] == marker, result

    after = _probe(
        "from pt_sdk import Context, Strategy\n"
        "class Ok(Strategy):\n"
        "    def on_candle(self, ctx: Context) -> None:\n"
        "        ctx.buy(quote=10)\n",
        {},
    )
    assert after["ok"] is True and after["intents"][0]["side"] == "BUY", after


def test_infinite_loop_stops_in_container_within_timeout(stack: None) -> None:
    limit_ms = 500
    result = _probe(
        (TESTER / "infinite_loop.py").read_text(encoding="utf-8"),
        {"candle_timeout_ms": limit_ms},
    )

    assert result["ok"] is False, result
    assert result["code"] == "strategy_timeout", result
    assert result["elapsed"] < (limit_ms + 500) / 1000, result  # measured inside the container

    after = _probe("builtin:echo", {})
    assert after["ok"] is True and after["intents"] == [], after
