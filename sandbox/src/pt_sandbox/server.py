"""Asyncio sandbox server: one session per connection.

Code that starts with "builtin:" runs in-process (used by the benchmark). Any other code is
strategy source and runs in a child process (`python -m pt_sandbox.runner`) per session, with
wall-clock timeouts enforced here. The child is killed when the session ends.
"""

import asyncio
import contextlib
import os
import sys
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
    resolved_limits,
)

SOCKET_MODE = 0o666
BUILTIN_PREFIX = "builtin:"
_CHILD_ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}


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
        return [{"side": "BUY", "type": "MARKET", "quantity": "1"}]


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
    load = await _await_load(reader, writer)
    if load is None:
        return
    if load.code.startswith(BUILTIN_PREFIX):
        await _run_builtin(load, reader, writer)
    else:
        await _run_child(load, reader, writer)


async def _await_load(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> Load | None:
    while True:
        message = await _receive(reader, writer)
        if message is None:
            continue
        if isinstance(message, Load):
            return message
        if isinstance(message, Close):
            return None
        await _reply_error(writer, "protocol_order", f"expected load, got {message.type}")


async def _run_builtin(
    load: Load, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    factory = STRATEGIES.get(load.code.removeprefix(BUILTIN_PREFIX))
    if factory is None:
        await _reply_error(writer, "strategy_unknown", f"no built-in strategy {load.code!r}")
        return
    strategy = factory()
    await write_frame(writer, Ready(load.session_id).to_dict())
    while True:
        message = await _receive(reader, writer)
        if isinstance(message, Close):
            return
        if isinstance(message, Candle):
            await write_frame(writer, Orders(strategy.on_candle(message)).to_dict())
        elif message is not None:
            await _reply_error(writer, "protocol_order", f"{message.type} is not expected here")


async def _run_child(
    load: Load, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    limits = resolved_limits(load.limits)
    child = await _spawn_runner()
    stdin = _stdin(child)
    try:
        await write_frame(stdin, load.to_dict())
        reply = await _child_reply(child, limits["load_timeout_ms"], "loading the strategy")
        await write_frame(writer, reply.to_dict())
        if not isinstance(reply, Ready):
            return
        while True:
            message = await _receive(reader, writer)
            if isinstance(message, Close):
                return
            if message is None:
                continue
            if not isinstance(message, Candle):
                await _reply_error(writer, "protocol_order", f"{message.type} is not expected here")
                continue
            await write_frame(stdin, message.to_dict())
            reply = await _child_reply(child, limits["candle_timeout_ms"], "on_candle")
            await write_frame(writer, reply.to_dict())
            if isinstance(reply, ErrorMessage):
                return
    finally:
        await _stop_child(child)


async def _spawn_runner() -> asyncio.subprocess.Process:
    env = {**os.environ, **_CHILD_ENV}
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "pt_sandbox.runner",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
    )


def _stdin(child: asyncio.subprocess.Process) -> asyncio.StreamWriter:
    if child.stdin is None:
        raise RuntimeError("runner was started without a stdin pipe")
    return child.stdin


async def _child_reply(child: asyncio.subprocess.Process, timeout_ms: int, what: str) -> AnyMessage:
    if child.stdout is None:
        raise RuntimeError("runner was started without a stdout pipe")
    try:
        frame = await asyncio.wait_for(read_frame(child.stdout), timeout_ms / 1000)
        return decode(frame)
    except TimeoutError:
        return ErrorMessage(
            "strategy_timeout",
            f"{what} took longer than {timeout_ms} ms",
            hint="make it return quickly; remove loops that never end or do less per candle",
        )
    except (ConnectionClosed, ValueError):
        return ErrorMessage(
            "strategy_exception",
            "strategy process stopped unexpectedly",
            hint="check for code that calls exit() or uses a forbidden module",
        )


async def _stop_child(child: asyncio.subprocess.Process) -> None:
    if child.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            child.kill()
    with contextlib.suppress(Exception):
        await child.wait()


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
