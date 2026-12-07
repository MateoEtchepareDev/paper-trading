import asyncio
import socket
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from mcp.shared.memory import create_connected_server_and_client_session

from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.config import Settings
from papertrading.main import build_services, build_tools

pytestmark = pytest.mark.network

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "sma_cross.py"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest_asyncio.fixture
async def sandbox_address() -> AsyncIterator[str]:
    port = free_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pt_sandbox", "--listen", f"tcp:127.0.0.1:{port}"
    )
    try:
        for _ in range(200):
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.05)
                continue
            writer.close()
            break
        yield f"tcp:127.0.0.1:{port}"
    finally:
        process.terminate()
        await process.wait()


def text_of(result: Any) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def test_real_sma_cross_backtest_under_a_minute(tmp_path: Path, sandbox_address: str) -> None:
    services = build_services(Settings(data_dir=tmp_path, sandbox_address=sandbox_address))
    server = build_mcp_server(build_tools(services))
    end = int(time.time() * 1000) // HOUR_MS * HOUR_MS
    start = end - 90 * DAY_MS
    code = EXAMPLE.read_text(encoding="utf-8")

    began = time.monotonic()
    async with create_connected_server_and_client_session(server) as client:
        result = await client.call_tool(
            "run_backtest",
            {
                "code": code,
                "symbol": "BTCUSDT",
                "timeframe": "1h",
                "start": str(start),
                "end": str(end),
            },
        )
    elapsed = time.monotonic() - began

    text = text_of(result)
    print(text)
    assert not result.isError, text
    assert ": done" in text, text
    assert "total return" in text
    assert elapsed < 60, f"backtest took {elapsed:.1f} s"
