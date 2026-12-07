import asyncio
import contextlib
from collections.abc import Sequence
from typing import Any

from pt_protocol.address import Address, TcpAddress, UnixAddress, parse_address
from pt_protocol.framing import ConnectionClosed, FrameTooLarge, read_frame, write_frame
from pt_protocol.messages import (
    AnyMessage,
    Candle,
    Close,
    ErrorMessage,
    Load,
    Orders,
    Ready,
    decode,
)


class SandboxError(Exception):
    """The sandbox answered with an error message."""

    def __init__(
        self,
        code: str,
        message: str,
        line: int | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.line = line
        self.hint = hint


class SandboxUnavailable(Exception):
    """The sandbox cannot be reached, or the connection dropped."""


async def _open_unix(path: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Unix sockets exist only off Windows. Where they do not, the sandbox is unreachable."""
    open_unix = getattr(asyncio, "open_unix_connection", None)
    if open_unix is None:
        raise SandboxUnavailable(f"unix sockets are not available here; cannot reach {path}")
    result: tuple[asyncio.StreamReader, asyncio.StreamWriter] = await open_unix(path)
    return result


class SandboxClient:
    def __init__(self, address: Address | str) -> None:
        self._address = parse_address(address) if isinstance(address, str) else address
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    async def open(
        self,
        session_id: str,
        code: str,
        params: dict[str, Any],
        *,
        symbol: dict[str, Any] | None = None,
        seed: int = 0,
        limits: dict[str, Any] | None = None,
        warmup: Sequence[dict[str, Any]] = (),
    ) -> Ready:
        await self._connect()
        load = Load(
            session_id,
            code,
            params,
            symbol or {},
            seed,
            limits or {},
            list(warmup),
        )
        await self._send(load)
        reply = await self._receive()
        if not isinstance(reply, Ready):
            raise SandboxError("protocol_order", f"expected ready, got {reply.type}")
        return reply

    async def send_candle(self, candle: Candle) -> Orders:
        await self._send(candle)
        reply = await self._receive()
        if not isinstance(reply, Orders):
            raise SandboxError("protocol_order", f"expected orders, got {reply.type}")
        return reply

    async def close(self) -> None:
        writer, self._writer, self._reader = self._writer, None, None
        if writer is None:
            return
        with contextlib.suppress(OSError):
            await write_frame(writer, Close().to_dict())
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()

    async def _connect(self) -> None:
        try:
            match self._address:
                case UnixAddress(path=path):
                    reader, writer = await _open_unix(path)
                case TcpAddress(host=host, port=port):
                    reader, writer = await asyncio.open_connection(host, port)
        except OSError as exc:
            raise SandboxUnavailable(f"cannot connect to sandbox at {self._address}") from exc
        self._reader, self._writer = reader, writer

    async def _send(self, message: AnyMessage) -> None:
        if self._writer is None:
            raise SandboxUnavailable("not connected to the sandbox")
        try:
            await write_frame(self._writer, message.to_dict())
        except OSError as exc:
            raise SandboxUnavailable("sandbox closed the connection") from exc

    async def _receive(self) -> AnyMessage:
        if self._reader is None:
            raise SandboxUnavailable("not connected to the sandbox")
        try:
            frame = await read_frame(self._reader)
        except (ConnectionClosed, OSError) as exc:
            raise SandboxUnavailable("sandbox closed the connection") from exc
        except (ValueError, FrameTooLarge) as exc:
            raise SandboxError("protocol_frame", str(exc)) from exc
        reply = decode(frame)
        if isinstance(reply, ErrorMessage):
            raise SandboxError(reply.code, reply.message, reply.line, reply.hint)
        return reply
