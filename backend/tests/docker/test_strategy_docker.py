import base64
import json
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parents[3]
SOCKET = "/run/pt/sandbox.sock"
SMA_EXAMPLE = ROOT / "examples" / "sma_cross.py"
STRATEGY_TESTS = ROOT / "sandbox" / "tests" / "strategies"
MIN_CANDLES_PER_SECOND = 1000
MAX_CANDLES = 8760

PROBE = """
import asyncio, base64, json, sys, time
from papertrading.adapters.outbound.sandbox.client import SandboxClient, SandboxError
from pt_protocol.address import UnixAddress
from pt_protocol.messages import Candle

async def main():
    code = base64.b64decode(sys.argv[1]).decode()
    limits = json.loads(base64.b64decode(sys.argv[2]))
    client = SandboxClient(UnixAddress(sys.argv[4]))
    await client.open("probe", code, {}, limits=limits)
    started = time.monotonic()
    try:
        for index in range(int(sys.argv[3])):
            candle = Candle(t=index, o=1.0, h=1.0, l=1.0, c=1.0, v=1.0, portfolio={"cash": 1000.0})
            await client.send_candle(candle)
        print(json.dumps({"ok": True, "elapsed": time.monotonic() - started}))
    except SandboxError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "line": exc.line,
                          "hint": exc.hint, "elapsed": time.monotonic() - started}))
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


def _probe(code: str, limits: dict[str, object], candles: int) -> dict[str, object]:
    result = _exec(
        "app",
        "python",
        "-c",
        PROBE,
        _b64(code),
        _b64(json.dumps(limits)),
        str(candles),
        SOCKET,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def stack() -> Iterator[None]:
    try:
        up = _compose("up", "-d", "--build", timeout=900)
        assert up.returncode == 0, up.stderr
        _wait_for_socket()
        yield
    finally:
        _compose("down", "-v", "--remove-orphans", timeout=300)


def _wait_for_socket(timeout_s: int = 60) -> None:
    probe = f"import socket,sys;s=socket.socket(socket.AF_UNIX);s.connect('{SOCKET}');sys.exit(0)"
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _exec("app", "python", "-c", probe, timeout=30).returncode == 0:
            return
        time.sleep(1)
    pytest.fail("sandbox socket never accepted a connection")


def test_sma_example_meets_candle_throughput(stack: None) -> None:
    sma_b64 = _b64(SMA_EXAMPLE.read_text(encoding="utf-8"))
    script = (
        f"printf %s {sma_b64} | base64 -d > /tmp/sma_cross.py && "
        f"python /app/scripts/bench_sandbox.py --address unix:{SOCKET} "
        f"--candles {MAX_CANDLES} --code-file /tmp/sma_cross.py"
    )
    result = _exec("app", "sh", "-c", script, timeout=300)

    assert result.returncode == 0, result.stderr
    rate = int(result.stdout.split("candles_per_second=")[1].split()[0])
    print(f"candles_per_second={rate}")
    assert rate >= MIN_CANDLES_PER_SECOND


def test_infinite_loop_is_stopped_in_the_container(stack: None) -> None:
    code = (STRATEGY_TESTS / "infinite_loop.py").read_text(encoding="utf-8")

    outcome = _probe(code, {"candle_timeout_ms": 500, "load_timeout_ms": 30000}, 1)

    assert outcome["ok"] is False
    assert outcome["code"] == "strategy_timeout"
    assert float(str(outcome["elapsed"])) < 1.0


def test_two_gigabytes_is_strategy_memory_in_the_container(stack: None) -> None:
    code = (STRATEGY_TESTS / "memory_hog.py").read_text(encoding="utf-8")

    outcome = _probe(code, {"load_timeout_ms": 30000}, 1)

    assert outcome["ok"] is False
    assert outcome["code"] == "strategy_memory"
    assert outcome["line"] == 8
