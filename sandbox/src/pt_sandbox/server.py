"""Asyncio sandbox server: one session per connection, strategy chosen by the load message."""

import asyncio
import contextlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from pt_protocol.address import Address, TcpAddress, UnixAddress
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

SOCKET_MODE = 0o666


class Strategy(Protocol):
    def on_candle(self, candle: Candle) -> list[dict[str, Any]]: ...


class _Echo:
    def on_candle(self, candle: Candle) -> list[dict[str, Any]]:
        return []


class _BuyEvery10:
    def __init__(self) -> None:
        self._count = 0

    def on_candle(self, candle: Candle) -> list[dict[str, Any]]:
        self._count += 1
        if self._count % 10:
            return []
        return [{"side": "buy", "type": "market", "size": 1.0}]


STRATEGIES: dict[str, Callable[[], Strategy]] = {"echo": _Echo, "buy_every_10": _BuyEvery10}


async def start_server(address: Address) -> asyncio.Server:
    match address:
        case UnixAddress(path=path):
            return await _start_unix(path)
        case TcpAddress(host=host, port=port):
            return await asyncio.start_server(_handle, host, port)


async def _start_unix(path: str) -> asyncio.Server:
    _remove_stale_socket(path)
    server = await asyncio.start_unix_server(_handle, path=path)  # pyright: ignore[reportAttributeAccessIssue]
    os.chmod(path, SOCKET_MODE)
    return server


def _remove_stale_socket(path: str) -> None:
    socket_path = Path(path)
    if socket_path.is_socket():
        socket_path.unlink()


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await _run_session(reader, writer)
    except (ConnectionError, ConnectionClosed, FrameTooLarge):
        pass
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()


async def _run_session(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    strategy = await _open(reader, writer)
    if strategy is None:
        return
    while True:
        message = await _receive(reader, writer)
        if isinstance(message, Close):
            return
        if isinstance(message, Candle):
            await write_frame(writer, Orders(strategy.on_candle(message)).to_dict())
        elif message is not None:
            await _reply_error(writer, "protocol_order", f"{message.type} is not expected here")


async def _open(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> Strategy | None:
    while True:
        message = await _receive(reader, writer)
        if message is None:
            continue
        if not isinstance(message, Load):
            await _reply_error(writer, "protocol_order", f"expected load, got {message.type}")
            continue
        factory = STRATEGIES.get(message.code)
        if factory is None:
            await _reply_error(writer, "strategy_unknown", f"no strategy named {message.code!r}")
            return None
        await write_frame(writer, Ready(message.session_id).to_dict())
        return factory()


async def _receive(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> AnyMessage | None:
    try:
        return decode(await read_frame(reader))
    except FrameTooLarge as exc:
        await _reply_error(writer, "protocol_frame", str(exc))
        raise
    except (ValueError, TypeError, KeyError) as exc:
        await _reply_error(writer, "protocol_order", f"malformed message: {exc}")
        return None


async def _reply_error(writer: asyncio.StreamWriter, code: str, message: str) -> None:
    await write_frame(writer, ErrorMessage(code, message).to_dict())
