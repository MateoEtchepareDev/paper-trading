import socket
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from papertrading.adapters.outbound.sandbox.client import (
    SandboxClient,
    SandboxError,
    SandboxUnavailable,
)
from pt_protocol.address import TcpAddress, UnixAddress
from pt_protocol.messages import Candle
from pt_sandbox.server import start_server


@pytest_asyncio.fixture
async def address() -> AsyncIterator[str]:
    server = await start_server(TcpAddress("127.0.0.1", 0))
    port = int(server.sockets[0].getsockname()[1])
    yield f"tcp:127.0.0.1:{port}"
    server.close()


def candle(index: int) -> Candle:
    return Candle(t=index, o=1.0, h=1.0, l=1.0, c=1.0, v=1.0, portfolio={})


async def test_buy_every_10_gives_ten_orders_over_100_candles(address: str) -> None:
    client = SandboxClient(address)
    await client.open("s1", "builtin:buy_every_10", {})

    orders = [order for i in range(100) for order in (await client.send_candle(candle(i))).intents]
    await client.close()

    assert len(orders) == 10
    assert orders[0]["side"] == "BUY"


async def test_unknown_strategy_raises_sandbox_error(address: str) -> None:
    client = SandboxClient(address)

    with pytest.raises(SandboxError) as info:
        await client.open("s1", "builtin:nope", {})
    await client.close()

    assert info.value.code == "strategy_unknown"
    assert info.value.line is None
    assert info.value.hint is None


async def test_client_works_again_after_a_failed_session(address: str) -> None:
    failing = SandboxClient(address)
    with pytest.raises(SandboxError):
        await failing.open("s1", "builtin:nope", {})
    await failing.close()

    client = SandboxClient(address)
    await client.open("s2", "builtin:echo", {})
    assert (await client.send_candle(candle(0))).intents == []
    await client.close()


async def test_unreachable_sandbox_raises_unavailable() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    client = SandboxClient(TcpAddress("127.0.0.1", port))

    with pytest.raises(SandboxUnavailable):
        await client.open("s1", "builtin:echo", {})
    await client.close()


async def test_a_missing_unix_socket_is_unavailable_not_a_crash(tmp_path) -> None:  # type: ignore[no-untyped-def]
    client = SandboxClient(UnixAddress(str(tmp_path / "missing.sock")))
    with pytest.raises(SandboxUnavailable):
        await client.open("s1", "builtin:echo", {})
    await client.close()


def test_the_unavailable_error_says_how_to_start_the_sandbox() -> None:
    from papertrading.adapters.outbound.sandbox.session import _unavailable

    info = _unavailable(SandboxUnavailable("cannot connect")).info
    assert info.code == "sandbox_unavailable"
    assert info.hint == (
        "start the sandbox: docker compose up sandbox, or set PT_SANDBOX_PORT for a host sandbox"
    )
