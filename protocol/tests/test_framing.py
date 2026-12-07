import asyncio
import struct

import pytest

from pt_protocol.framing import (
    MAX_FRAME_BYTES,
    ConnectionClosed,
    FrameTooLarge,
    read_frame,
    write_frame,
)
from pt_protocol.messages import Candle, Close, ErrorMessage, Load, Orders, Ready

FRAME_SAMPLES: list[dict[str, object]] = [
    Load("s1", "echo", {"fee": 0.1}).to_dict(),
    Ready("s1").to_dict(),
    Candle(t=1, o=1.0, h=2.0, l=0.5, c=1.5, v=10.0, portfolio={}).to_dict(),
    Orders([{"side": "buy"}]).to_dict(),
    ErrorMessage("protocol_order", "bad", line=None, hint=None).to_dict(),
    Close().to_dict(),
]


class BufferWriter:
    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        return None


def _reader_with(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


@pytest.mark.parametrize("message", FRAME_SAMPLES, ids=lambda m: str(m["type"]))
async def test_message_survives_frame_round_trip(message: dict[str, object]) -> None:
    writer = BufferWriter()

    await write_frame(writer, message)
    received = await read_frame(_reader_with(bytes(writer.data)))

    assert received == message


async def test_frame_has_four_byte_big_endian_length_prefix() -> None:
    writer = BufferWriter()

    await write_frame(writer, {"type": "close"})

    body = bytes(writer.data[4:])
    assert struct.unpack(">I", bytes(writer.data[:4]))[0] == len(body)
    assert body == b'{"type":"close"}'


async def test_write_frame_rejects_frame_over_8_mib() -> None:
    writer = BufferWriter()

    with pytest.raises(FrameTooLarge):
        await write_frame(writer, {"blob": "x" * MAX_FRAME_BYTES})

    assert writer.data == b""


async def test_read_frame_rejects_declared_length_over_8_mib() -> None:
    header = struct.pack(">I", MAX_FRAME_BYTES + 1)

    with pytest.raises(FrameTooLarge):
        await read_frame(_reader_with(header))


async def test_read_frame_raises_connection_closed_on_clean_end() -> None:
    with pytest.raises(ConnectionClosed):
        await read_frame(_reader_with(b""))


async def test_read_frame_raises_connection_closed_mid_frame() -> None:
    truncated = struct.pack(">I", 10) + b"{}"

    with pytest.raises(ConnectionClosed):
        await read_frame(_reader_with(truncated))
