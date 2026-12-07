import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.docker

ROOT = Path(__file__).resolve().parents[3]
SOCKET = "/run/pt/sandbox.sock"
BENCH_TIMEOUT_S = 300


def _compose(*args: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _exec(service: str, *command: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return _compose("exec", "-T", service, *command, timeout=timeout)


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
        _compose("down", "-v", "--remove-orphans", timeout=300)


def test_benchmark_runs_in_app_container_over_unix_socket(stack: None) -> None:
    result = _exec(
        "app",
        "python",
        "/app/scripts/bench_sandbox.py",
        "--address",
        f"unix:{SOCKET}",
        "--candles",
        "20000",
        timeout=BENCH_TIMEOUT_S,
    )

    assert result.returncode == 0, result.stderr
    assert "candles_per_second=" in result.stdout


def test_sandbox_cannot_open_tcp_to_internet(stack: None) -> None:
    probe = "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)"

    result = _exec("sandbox", "python", "-c", probe)

    assert result.returncode != 0
    assert "Network is unreachable" in result.stderr or "OSError" in result.stderr


def test_sandbox_runs_as_non_root_and_writes_only_to_tmp(stack: None) -> None:
    uid = _exec("sandbox", "id", "-u")
    assert uid.returncode == 0
    assert uid.stdout.strip() != "0"

    for path in ("/app/probe", "/probe"):
        result = _exec("sandbox", "sh", "-c", f"touch {path}")
        assert result.returncode != 0
        assert "Read-only file system" in result.stderr
    assert _exec("sandbox", "sh", "-c", "touch /tmp/probe").returncode == 0
