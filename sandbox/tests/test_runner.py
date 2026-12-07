import asyncio
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
import pytest_asyncio
from support import EXAMPLES_DIR, SYMBOL, generated_candles, strategy_source, warmup_rows

from pt_protocol.address import TcpAddress
from pt_protocol.framing import read_frame, write_frame
from pt_protocol.messages import Close, ErrorMessage, Load, Orders, Ready, decode
from pt_sandbox.server import start_server

LOAD_LIMITS: dict[str, Any] = {"load_timeout_ms": 30_000}
needs_rlimit = pytest.mark.skipif(sys.platform == "win32", reason="resource limits are Linux only")


@dataclass
class Peer:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    async def send(self, message: Any) -> None:
        await write_frame(self.writer, message.to_dict())

    async def receive(self) -> Any:
        return decode(await read_frame(self.reader))

    async def close(self) -> None:
        self.writer.close()
        await self.writer.wait_closed()


@pytest_asyncio.fixture
async def port() -> AsyncIterator[int]:
    server = await start_server(TcpAddress("127.0.0.1", 0))
    yield int(server.sockets[0].getsockname()[1])
    server.close()


async def open_strategy(
    port: int,
    code: str,
    *,
    params: dict[str, Any] | None = None,
    limits: dict[str, Any] | None = None,
    warmup: list[dict[str, Any]] | None = None,
    seed: int = 0,
) -> tuple[Peer, Any]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    peer = Peer(reader, writer)
    load = Load(
        "s1",
        code,
        params or {},
        SYMBOL,
        seed,
        limits or LOAD_LIMITS,
        warmup or [],
    )
    await peer.send(load)
    return peer, await peer.receive()


async def run_candles(peer: Peer, count: int) -> list[Orders]:
    replies: list[Orders] = []
    for candle in generated_candles(count):
        await peer.send(candle)
        reply = await peer.receive()
        assert isinstance(reply, Orders), reply
        replies.append(reply)
    return replies


async def expect_error(
    port: int, code: str, *, params: dict[str, Any] | None = None
) -> ErrorMessage:
    peer, reply = await open_strategy(port, code, params=params)
    assert isinstance(reply, ErrorMessage), reply
    await peer.close()
    return reply


async def server_still_serves(port: int) -> None:
    peer, reply = await open_strategy(port, "builtin:echo")
    assert isinstance(reply, Ready)
    await peer.send(generated_candles(1)[0])
    assert await peer.receive() == Orders([])
    await peer.close()


async def test_sma_example_runs_in_a_child_and_returns_intents(port: int) -> None:
    code = (EXAMPLES_DIR / "sma_cross.py").read_text(encoding="utf-8")
    peer, reply = await open_strategy(port, code, warmup=warmup_rows(30))

    assert isinstance(reply, Ready)
    assert reply.params == {"fast": 10, "slow": 30, "risk_pct": 95.0}
    assert reply.warmup_needed == 0
    replies = await run_candles(peer, 60)
    await peer.send(Close())
    await peer.close()

    intents = [intent for reply in replies for intent in reply.intents]
    assert intents
    assert intents[0]["side"] == "BUY"
    assert intents[0]["type"] == "MARKET"


async def test_ready_reports_warmup_still_needed(port: int) -> None:
    peer, reply = await open_strategy(port, strategy_source("noisy"), warmup=warmup_rows(0))
    assert isinstance(reply, Ready)
    assert reply.warmup_needed == 1
    await peer.close()


async def test_strategy_print_does_not_break_frames(port: int) -> None:
    peer, reply = await open_strategy(port, strategy_source("noisy"))
    assert isinstance(reply, Ready)

    replies = await run_candles(peer, 3)
    await peer.close()

    assert [reply.logs for reply in replies] == [["kept"], ["kept"], ["kept"]]


async def test_same_strategy_seed_and_candles_give_same_intents(port: int) -> None:
    code = strategy_source("good_random")
    first_peer, _ = await open_strategy(port, code, params={"chance": 0.5}, seed=7)
    first = await run_candles(first_peer, 50)
    await first_peer.close()
    second_peer, _ = await open_strategy(port, code, params={"chance": 0.5}, seed=7)
    second = await run_candles(second_peer, 50)
    await second_peer.close()

    assert [r.intents for r in first] == [r.intents for r in second]
    assert any(r.intents for r in first)


@pytest.mark.parametrize(
    ("name", "code_name", "expected_code", "expected_line"),
    [
        ("syntax", "strategy_syntax", "strategy_syntax", 2),
        ("no_class", "no_class", "strategy_no_class", None),
        ("no_on_candle", "no_on_candle", "strategy_no_class", None),
        ("import_os", "import_os", "import_not_allowed", 1),
        ("import_third_party", "import_third_party", "import_not_allowed", 1),
        ("index_error", "index_error", "strategy_exception", 8),
        ("bad_order_args", "bad_order_args", "order_args", 8),
        ("quote_sell", "quote_sell", "order_args", 8),
    ],
)
async def test_each_error_code_has_line_and_hint(
    port: int, name: str, code_name: str, expected_code: str, expected_line: int | None
) -> None:
    code = "x = 1\ndef broken(:\n    pass\n" if name == "syntax" else strategy_source(code_name)

    peer, reply = await open_strategy(port, code)
    if isinstance(reply, Ready):
        await peer.send(generated_candles(1)[0])
        reply = await peer.receive()
    await peer.close()

    assert isinstance(reply, ErrorMessage), reply
    assert reply.code == expected_code
    assert reply.hint
    if expected_line is not None:
        assert reply.line == expected_line
    await server_still_serves(port)


async def test_bad_params_are_strategy_params_with_hint(port: int) -> None:
    peer, reply = await open_strategy(port, strategy_source("with_params"), params={"fast": "x"})
    await peer.close()

    assert isinstance(reply, ErrorMessage)
    assert reply.code == "strategy_params"
    assert reply.hint
    await server_still_serves(port)


async def test_infinite_loop_is_stopped_within_the_candle_timeout(port: int) -> None:
    limits = {"candle_timeout_ms": 300, "load_timeout_ms": 30_000}
    peer, reply = await open_strategy(port, strategy_source("infinite_loop"), limits=limits)
    assert isinstance(reply, Ready)

    started = time.monotonic()
    await peer.send(generated_candles(1)[0])
    reply = await peer.receive()
    elapsed_ms = (time.monotonic() - started) * 1000
    await peer.close()

    assert isinstance(reply, ErrorMessage)
    assert reply.code == "strategy_timeout"
    assert elapsed_ms < 300 + 500
    await server_still_serves(port)


@needs_rlimit
async def test_allocating_two_gigabytes_is_strategy_memory(port: int) -> None:
    peer, reply = await open_strategy(port, strategy_source("memory_hog"))
    assert isinstance(reply, Ready)

    await peer.send(generated_candles(1)[0])
    reply = await peer.receive()
    await peer.close()

    assert isinstance(reply, ErrorMessage)
    assert reply.code == "strategy_memory"
    await server_still_serves(port)


async def test_missing_on_candle_error_reaches_the_client_with_the_class_line(port: int) -> None:
    code = "from pt_sdk import Strategy\n\n\nclass Empty(Strategy):\n    warmup = 1\n"

    peer, reply = await open_strategy(port, code)
    await peer.close()

    assert isinstance(reply, ErrorMessage)
    assert reply.code == "strategy_no_class"
    assert reply.line == 4
    await server_still_serves(port)
