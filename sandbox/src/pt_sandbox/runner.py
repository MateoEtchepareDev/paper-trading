"""Child process for one strategy session: frames on stdin, replies on stdout.

The server starts `python -m pt_sandbox.runner` per session. Strategy print() goes to stderr
because fd 1 is pointed at stderr after the frame stream is claimed.
"""

import importlib
import json
import os
import random
import struct
import sys
import traceback
from collections import deque
from collections.abc import Mapping, Sequence
from types import ModuleType
from typing import Any, BinaryIO, cast

import numpy as np
import pandas  # noqa: F401 - imported before the memory limit so the baseline includes it

import pt_sdk  # noqa: F401
from pt_protocol.framing import MAX_FRAME_BYTES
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
from pt_sandbox.loader import STRATEGY_FILE, load_strategy
from pt_sdk import Strategy
from pt_sdk.context import Bars, Context, Session, StrategyError, Symbol

MIB = 1024 * 1024
CPU_BACKSTOP_S = 600
Row = tuple[int, float, float, float, float, float]
_HEADER = struct.Struct(">I")
_HINTS: dict[type[BaseException], str] = {
    IndexError: "an index is past the candles available; check warmup and max_lookback",
    KeyError: "a dict key is missing; use .get(key, default)",
    ZeroDivisionError: "guard the division, for example with `if denominator > 0`",
    NameError: "a name is not defined; import it at the top or fix the spelling",
    AttributeError: "no such attribute; ctx fields are listed in the strategy guide",
    TypeError: "wrong argument or type; ctx.position, ctx.cash and ctx.equity are floats",
    ValueError: "a value is out of range or has the wrong shape for this call",
}


class Runtime:
    def __init__(self, strategy: Strategy, symbol: Symbol, max_lookback: int) -> None:
        self._strategy = strategy
        self._symbol = symbol
        self._rows: deque[Row] = deque(maxlen=max_lookback)
        self._session = Session()

    def start(self, warmup: Sequence[Row]) -> None:
        self._rows.extend(warmup)
        self._strategy.on_start(self._context({}))

    def step(self, candle: Candle) -> Orders:
        self._rows.append((candle.t, candle.o, candle.h, candle.l, candle.c, candle.v))
        ctx = self._context(candle.portfolio)
        for fill in ctx.fills:
            self._strategy.on_fill(ctx, fill)
        if len(self._rows) >= self._strategy.warmup:
            self._strategy.on_candle(ctx)
        return self._flush()

    def _context(self, portfolio: Mapping[str, object]) -> Context:
        return Context(self._symbol, _to_bars(list(self._rows)), portfolio, self._session)

    def _flush(self) -> Orders:
        intents, logs = self._session.intents, self._session.logs
        self._session.intents = []
        self._session.logs = []
        return Orders(intents, logs)


def main() -> int:
    stdin, stdout = _claim_stdio()
    try:
        runtime, ready = _open(stdin)
        _write(stdout, ready)
    except Exception as exc:
        _write(stdout, _error_for(exc))
        return 1
    return _serve(stdin, stdout, runtime)


def _serve(stdin: BinaryIO, stdout: BinaryIO, runtime: Runtime) -> int:
    while True:
        try:
            message = _read_message(stdin)
        except EOFError:
            return 0
        if isinstance(message, Close):
            return 0
        if not isinstance(message, Candle):
            _write(stdout, ErrorMessage("protocol_order", f"{message.type} is not expected here"))
            return 1
        try:
            _write(stdout, runtime.step(message))
        except Exception as exc:
            _write(stdout, _error_for(exc))
            return 1


def _open(stdin: BinaryIO) -> tuple[Runtime, Ready]:
    load = _read_message(stdin)
    if not isinstance(load, Load):
        raise StrategyError("protocol_order", f"expected load, got {load.type}")
    limits = resolved_limits(load.limits)
    _apply_memory_limit(limits["memory_mb"])
    _seed(load.seed)
    strategy = load_strategy(load.code, load.params)
    if strategy.warmup > limits["max_lookback"]:
        raise StrategyError(
            "strategy_params",
            f"warmup {strategy.warmup} is larger than max_lookback {limits['max_lookback']}",
            "lower warmup or raise limits.max_lookback",
        )
    runtime = Runtime(strategy, Symbol.from_dict(load.symbol), limits["max_lookback"])
    history = [_row(item) for item in load.warmup]
    runtime.start(history)
    needed = max(0, strategy.warmup - len(history))
    return runtime, Ready(load.session_id, dict(vars(strategy.p)), needed)


def _claim_stdio() -> tuple[BinaryIO, BinaryIO]:
    frames = cast(BinaryIO, os.fdopen(os.dup(1), "wb"))
    os.dup2(2, 1)
    return sys.stdin.buffer, frames


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            raise EOFError("stdin closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_message(stream: BinaryIO) -> AnyMessage:
    (length,) = _HEADER.unpack(_read_exact(stream, _HEADER.size))
    if length > MAX_FRAME_BYTES:
        raise StrategyError("protocol_frame", f"frame of {length} bytes is too large")
    data = json.loads(_read_exact(stream, length))
    return decode(data)


def _write(stream: BinaryIO, message: AnyMessage) -> None:
    body = json.dumps(message.to_dict(), separators=(",", ":")).encode("utf-8")
    stream.write(_HEADER.pack(len(body)) + body)
    stream.flush()


def _error_for(exc: BaseException) -> ErrorMessage:
    if isinstance(exc, StrategyError):
        line = exc.line if exc.line is not None else _strategy_line(exc)
        return ErrorMessage(exc.code, exc.message, line, exc.hint)
    if isinstance(exc, SyntaxError):
        return ErrorMessage(
            "strategy_syntax",
            exc.msg,
            exc.lineno,
            "fix the syntax at the line shown",
        )
    if isinstance(exc, MemoryError):
        return ErrorMessage(
            "strategy_memory",
            "strategy used more memory than allowed",
            _strategy_line(exc),
            "use smaller arrays or a smaller max_lookback",
        )
    return ErrorMessage(
        "strategy_exception",
        f"{type(exc).__name__}: {exc}",
        _strategy_line(exc),
        _HINTS.get(type(exc), "fix the exception at the line shown"),
    )


def _strategy_line(exc: BaseException) -> int | None:
    line: int | None = None
    for frame in traceback.extract_tb(exc.__traceback__):
        if frame.filename == STRATEGY_FILE:
            line = frame.lineno
    return line


def _row(item: Mapping[str, Any]) -> Row:
    return (
        int(item["t"]),
        float(item["o"]),
        float(item["h"]),
        float(item["l"]),
        float(item["c"]),
        float(item["v"]),
    )


def _to_bars(rows: list[Row]) -> Bars:
    t, o, h, low, c, v = zip(*rows, strict=False) if rows else ((),) * 6
    return Bars(
        time=np.asarray(t, dtype=np.int64),
        open=np.asarray(o, dtype=np.float64),
        high=np.asarray(h, dtype=np.float64),
        low=np.asarray(low, dtype=np.float64),
        close=np.asarray(c, dtype=np.float64),
        volume=np.asarray(v, dtype=np.float64),
    )


def _seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed % 2**32)


def _apply_memory_limit(memory_mb: int) -> None:
    resource = _resource()
    if resource is None:
        return
    limit = _address_space_bytes() + memory_mb * MIB
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    _, cpu_hard = resource.getrlimit(resource.RLIMIT_CPU)
    cpu_soft = CPU_BACKSTOP_S
    if cpu_hard != resource.RLIM_INFINITY:
        cpu_soft = min(CPU_BACKSTOP_S, cpu_hard)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_soft, cpu_hard))


def _resource() -> ModuleType | None:
    try:
        return importlib.import_module("resource")
    except ImportError:
        return None


def _address_space_bytes() -> int:
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("VmSize:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
