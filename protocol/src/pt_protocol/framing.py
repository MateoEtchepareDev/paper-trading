"""Length-prefixed JSON frames: a 4-byte big-endian length, then UTF-8 JSON."""

import asyncio
import json
import struct
from collections.abc import Mapping
from typing import Any, Protocol

MAX_FRAME_BYTES = 8 * 1024 * 1024
_HEADER = struct.Struct(">I")


class ConnectionClosed(Exception):
    """The peer closed the stream, cleanly or in the middle of a frame."""


class FrameTooLarge(ValueError):
    """A frame is bigger than MAX_FRAME_BYTES."""


class FrameWriter(Protocol):
    def write(self, data: bytes) -> None: ...

    async def drain(self) -> None: ...


async def write_frame(writer: FrameWriter, obj: Mapping[str, Any]) -> None:
    body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_FRAME_BYTES:
        raise FrameTooLarge(f"frame of {len(body)} bytes exceeds {MAX_FRAME_BYTES}")
    writer.write(_HEADER.pack(len(body)) + body)
    await writer.drain()


async def read_frame(reader: asyncio.StreamReader) -> dict[str, Any]:
    try:
        (length,) = _HEADER.unpack(await reader.readexactly(_HEADER.size))
        if length > MAX_FRAME_BYTES:
            raise FrameTooLarge(f"frame of {length} bytes exceeds {MAX_FRAME_BYTES}")
        body = await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise ConnectionClosed("end of stream") from exc
    obj = json.loads(body)
    if not isinstance(obj, dict):
        raise ValueError("frame is not a JSON object")
    return obj
