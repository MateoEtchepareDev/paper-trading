import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
import pytest_asyncio

from pt_protocol.address import TcpAddress
from pt_protocol.framing import ConnectionClosed, read_frame, write_frame
from pt_protocol.messages import Candle, Close, ErrorMessage, Load, Orders, Ready, decode
from pt_sandbox.server import start_server


@dataclass
class Peer:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    async def send(self, data: dict[str, object]) -> None:
        await write_frame(self.writer, data)

    async def receive(self) -> dict[str, object]:
        return await read_frame(self.reader)

    async def close(self) -> None:
        self.writer.close()
        await self.writer.wait_closed()


@pytest_asyncio.fixture
async def port() -> AsyncIterator[int]:
    server = await start_server(TcpAddress("127.0.0.1", 0))
    yield int(server.sockets[0].getsockname()[1])
    server.close()


async def connect(port: int) -> Peer:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    return Peer(reader, writer)


def candle(index: int) -> dict[str, object]:
    return Candle(t=index, o=1.0, h=1.0, l=1.0, c=1.0, v=1.0, portfolio={}).to_dict()


async def open_session(port: int, code: str) -> Peer:
    peer = await connect(port)
    await peer.send(Load("s1", code, {}).to_dict())
    assert decode(await peer.receive()) == Ready("s1")
    return peer


async def test_buy_every_10_returns_exactly_ten_buys_for_100_candles(port: int) -> None:
    peer = await open_session(port, "builtin:buy_every_10")
    order_counts: list[int] = []
    for index in range(100):
        await peer.send(candle(index))
        reply = decode(await peer.receive())
        assert isinstance(reply, Orders)
        order_counts.append(len(reply.intents))
    await peer.send(Close().to_dict())
    await peer.close()

    assert sum(order_counts) == 10
    assert [i + 1 for i, n in enumerate(order_counts) if n] == list(range(10, 101, 10))


async def test_echo_returns_no_orders(port: int) -> None:
    peer = await open_session(port, "builtin:echo")
    await peer.send(candle(0))

    assert decode(await peer.receive()) == Orders([])
    await peer.close()


async def test_unknown_strategy_is_reported_and_server_keeps_serving(port: int) -> None:
    peer = await connect(port)
    await peer.send(Load("s1", "builtin:nope", {}).to_dict())

    reply = decode(await peer.receive())
    assert isinstance(reply, ErrorMessage)
    assert reply.code == "strategy_unknown"
    with pytest.raises(ConnectionClosed):
        await peer.receive()
    await peer.close()

    peer = await open_session(port, "builtin:echo")
    await peer.send(candle(0))
    assert decode(await peer.receive()) == Orders([])
    await peer.close()


async def test_candle_before_load_is_protocol_order_error(port: int) -> None:
    peer = await connect(port)
    await peer.send(candle(0))

    reply = decode(await peer.receive())
    assert isinstance(reply, ErrorMessage)
    assert reply.code == "protocol_order"
    await peer.send(Load("s1", "builtin:echo", {}).to_dict())
    assert decode(await peer.receive()) == Ready("s1")
    await peer.close()


async def test_unknown_message_type_is_protocol_order_error(port: int) -> None:
    peer = await open_session(port, "builtin:echo")
    await peer.send({"type": "bogus"})

    reply = decode(await peer.receive())
    assert isinstance(reply, ErrorMessage)
    assert reply.code == "protocol_order"
    await peer.close()


async def test_client_disconnect_mid_session_does_not_stop_server(port: int) -> None:
    peer = await open_session(port, "builtin:buy_every_10")
    await peer.send(candle(0))
    await peer.receive()
    await peer.close()

    peer = await open_session(port, "builtin:echo")
    await peer.send(candle(1))
    assert decode(await peer.receive()) == Orders([])
    await peer.close()


async def test_malformed_candle_is_protocol_order_error_and_session_continues(port: int) -> None:
    peer = await open_session(port, "builtin:echo")
    bad = candle(0) | {"o": None}
    await peer.send(bad)

    reply = decode(await peer.receive())
    assert isinstance(reply, ErrorMessage)
    assert reply.code == "protocol_order"
    await peer.send(candle(1))
    assert isinstance(decode(await peer.receive()), Orders)
    await peer.close()


async def test_oversize_frame_header_is_protocol_frame_error(port: int) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write((9 * 1024 * 1024).to_bytes(4, "big"))
    await writer.drain()

    reply = decode(await read_frame(reader))
    assert isinstance(reply, ErrorMessage)
    assert reply.code == "protocol_frame"
    writer.close()
    peer = await open_session(port, "builtin:echo")
    await peer.close()
