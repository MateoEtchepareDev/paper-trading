"""F09 tester checks: strategies written from the guide, error UX, limits, determinism,
no look-ahead, print, state and log, and the guide itself. Runs the server over TCP on the host."""

import asyncio
import contextlib
import dataclasses
import re
import sys
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import pytest_asyncio
from support import EXAMPLES_DIR, GUIDE_PATH, SYMBOL, generated_candles

from pt_protocol.address import TcpAddress
from pt_protocol.framing import read_frame, write_frame
from pt_protocol.messages import Candle, Close, ErrorMessage, Load, Orders, Ready, decode
from pt_sandbox.server import start_server
from pt_sdk import Context

TESTER_DIR = Path(__file__).resolve().parent / "strategies_tester"
STEP = Decimal(SYMBOL["step"])
BINANCE_TYPES = {
    "MARKET",
    "LIMIT",
    "LIMIT_MAKER",
    "STOP_LOSS",
    "STOP_LOSS_LIMIT",
    "TAKE_PROFIT",
    "TAKE_PROFIT_LIMIT",
}
WINDOWS = sys.platform == "win32"


def load_tester(name: str) -> str:
    return (TESTER_DIR / f"{name}.py").read_text(encoding="utf-8")


def breakout_candles() -> list[Candle]:
    """Generated candles with a sharp rally from candle 150, so a 20-candle breakout fires."""
    out: list[Candle] = []
    for index, candle in enumerate(generated_candles(300)):
        shift = 2.0 * min(max(index - 149, 0), 12)
        out.append(
            dataclasses.replace(
                candle,
                o=candle.o + shift,
                h=candle.h + shift,
                l=candle.l + shift,
                c=candle.c + shift,
            )
        )
    return out


def marker_line(code: str, marker: str) -> int:
    for number, line in enumerate(code.splitlines(), start=1):
        if marker in line:
            return number
    raise AssertionError(f"marker {marker!r} not found in source")


@pytest_asyncio.fixture
async def port():
    server = await start_server(TcpAddress("127.0.0.1", 0))
    yield int(server.sockets[0].getsockname()[1])
    server.close()
    await server.wait_closed()


class Book:
    """Fills MARKET orders at the next candle's open, so that sells have a position."""

    def __init__(self, cash: float = 1000.0) -> None:
        self.position = 0.0
        self.cash = cash
        self.pending: list[dict[str, Any]] = []

    def portfolio(self, open_: float, close: float) -> dict[str, Any]:
        fills: list[dict[str, Any]] = []
        for intent in self.pending:
            if "quantity" in intent:
                qty = float(intent["quantity"])
            else:
                qty = float(intent["quote_order_qty"]) / open_
            sign = 1.0 if intent["side"] == "BUY" else -1.0
            self.position += sign * qty
            self.cash -= sign * qty * open_
            fills.append({"side": intent["side"], "price": open_, "quantity": qty})
        self.pending = []
        return {
            "position": self.position,
            "cash": self.cash,
            "equity": self.cash + self.position * close,
            "open_orders": [],
            "fills": fills,
            "rejected": [],
        }

    def record(self, intents: list[dict[str, Any]]) -> None:
        self.pending = [i for i in intents if i.get("type") == "MARKET"]


@dataclass
class Outcome:
    ready: Ready | None = None
    error: ErrorMessage | None = None
    orders: list[Orders] = field(default_factory=list)
    latencies_ms: list[float] = field(default_factory=list)
    candles_sent: int = 0


async def run_strategy(
    port: int,
    code: str,
    candles: list[Candle],
    *,
    params: dict[str, Any] | None = None,
    seed: int = 0,
    limits: dict[str, Any] | None = None,
    simulate: bool = True,
) -> Outcome:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    outcome = Outcome()
    try:
        load = Load("t1", code, params or {}, SYMBOL, seed, limits or {}, [])
        await write_frame(writer, load.to_dict())
        reply = decode(await read_frame(reader))
        if isinstance(reply, ErrorMessage):
            outcome.error = reply
            return outcome
        assert isinstance(reply, Ready), reply
        outcome.ready = reply
        book = Book()
        for candle in candles:
            portfolio = book.portfolio(candle.o, candle.c) if simulate else candle.portfolio
            started = time.perf_counter()
            await write_frame(writer, dataclasses.replace(candle, portfolio=portfolio).to_dict())
            reply = decode(await read_frame(reader))
            outcome.latencies_ms.append((time.perf_counter() - started) * 1000)
            outcome.candles_sent += 1
            if isinstance(reply, ErrorMessage):
                outcome.error = reply
                return outcome
            assert isinstance(reply, Orders), reply
            outcome.orders.append(reply)
            book.record(reply.intents)
        await write_frame(writer, Close().to_dict())
    finally:
        writer.close()
        with contextlib.suppress(ConnectionError):
            await writer.wait_closed()
    return outcome


async def assert_server_serves(port: int) -> None:
    """After any error the server must still start a new session and answer candles."""
    outcome = await run_strategy(port, "builtin:echo", generated_candles(2))
    assert outcome.error is None, outcome.error
    assert [o.intents for o in outcome.orders] == [[], []]


def all_intents(outcome: Outcome) -> list[dict[str, Any]]:
    return [intent for order in outcome.orders for intent in order.intents]


def assert_valid_intent(intent: dict[str, Any], close: float) -> None:
    if "cancel" in intent:
        return
    assert intent["side"] in {"BUY", "SELL"}, intent
    assert intent["type"] in BINANCE_TYPES, intent
    assert isinstance(intent["client_order_id"], str), intent
    for key in ("quantity", "quote_order_qty", "price", "stop_price"):
        if key in intent:
            assert isinstance(intent[key], str), (key, intent)
            assert Decimal(intent[key]) > 0, (key, intent)
    if "quantity" in intent:
        quantity = Decimal(intent["quantity"])
        assert quantity % STEP == 0, f"quantity not a multiple of step: {intent}"
        assert quantity >= Decimal(SYMBOL["min_qty"]), intent
        if intent["type"] == "MARKET":
            notional = quantity * Decimal(str(close))
            assert notional >= Decimal(SYMBOL["min_notional"]), intent
    if "time_in_force" in intent:
        assert intent["time_in_force"] in {"GTC", "IOC", "FOK"}, intent


# Check 1: strategies written from the guide alone -------------------------------------------


@pytest.mark.parametrize("name", ["ema_momentum", "breakout_stops", "dca_quote", "trailing_exit"])
async def test_llm_written_strategy_loads_and_emits_valid_intents(port: int, name: str) -> None:
    candles = breakout_candles() if name == "breakout_stops" else generated_candles(300)
    outcome = await run_strategy(port, load_tester(name), candles)

    assert outcome.error is None, outcome.error
    assert outcome.candles_sent == 300
    for candle, order in zip(candles, outcome.orders, strict=True):
        for intent in order.intents:
            assert_valid_intent(intent, candle.c)
    assert all_intents(outcome), f"{name} produced no intents over 300 candles"


async def test_dca_quote_buys_50_every_24_candles(port: int) -> None:
    outcome = await run_strategy(port, load_tester("dca_quote"), generated_candles(300))

    assert outcome.error is None, outcome.error
    fired = [i for i, order in enumerate(outcome.orders, start=1) if order.intents]
    assert fired == list(range(24, 301, 24))
    assert {i["quote_order_qty"] for i in all_intents(outcome)} == {"50"}
    assert {i["type"] for i in all_intents(outcome)} == {"MARKET"}


async def test_trailing_exit_sends_stop_loss_with_trailing_delta(port: int) -> None:
    outcome = await run_strategy(port, load_tester("trailing_exit"), generated_candles(300))

    assert outcome.error is None, outcome.error
    sells = [i for i in all_intents(outcome) if i["side"] == "SELL"]
    assert sells, "no trailing sell was placed"
    assert {i["type"] for i in sells} == {"STOP_LOSS"}
    assert {i["trailing_delta"] for i in sells} == {500}
    assert all("stop_price" in i for i in sells)


async def test_breakout_places_stop_loss_and_take_profit(port: int) -> None:
    outcome = await run_strategy(port, load_tester("breakout_stops"), breakout_candles())

    assert outcome.error is None, outcome.error
    types = {i["type"] for i in all_intents(outcome)}
    assert "MARKET" in types and "STOP_LOSS" in types and "TAKE_PROFIT" in types, types


@pytest.mark.parametrize("path", sorted(EXAMPLES_DIR.glob("*.py")), ids=lambda p: p.name)
async def test_shipped_examples_load_and_report_params(port: int, path: Path) -> None:
    outcome = await run_strategy(port, path.read_text(encoding="utf-8"), generated_candles(300))

    assert outcome.error is None, outcome.error
    assert outcome.ready is not None and outcome.ready.params
    for candle, order in zip(generated_candles(300), outcome.orders, strict=True):
        for intent in order.intents:
            assert_valid_intent(intent, candle.c)


def guide_code_blocks() -> list[str]:
    text = GUIDE_PATH.read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    return [block for block in blocks if "(Strategy)" in block]


@pytest.mark.parametrize("index", range(len(guide_code_blocks())))
async def test_guide_strategy_examples_run(port: int, index: int) -> None:
    outcome = await run_strategy(port, guide_code_blocks()[index], generated_candles(300))

    assert outcome.error is None, outcome.error
    assert outcome.candles_sent == 300


# Check 2: error UX ----------------------------------------------------------------------------


async def test_missing_on_candle_is_strategy_no_class(port: int) -> None:
    outcome = await run_strategy(port, load_tester("err_missing_on_candle"), [])

    assert outcome.error is not None
    assert outcome.error.code == "strategy_no_class", outcome.error
    assert "on_candle" in (outcome.error.hint or ""), outcome.error
    await assert_server_serves(port)


async def test_typo_attribute_points_at_its_line(port: int) -> None:
    code = load_tester("err_typo_attr")
    outcome = await run_strategy(port, code, generated_candles(3))

    assert outcome.error is not None
    assert outcome.error.code == "strategy_exception", outcome.error
    assert outcome.error.line == marker_line(code, "MARK_TYPO"), outcome.error
    assert "closee" in outcome.error.message, outcome.error
    await assert_server_serves(port)


async def test_zero_division_on_candle_5_points_at_its_line(port: int) -> None:
    code = load_tester("err_zero_division")
    outcome = await run_strategy(port, code, generated_candles(10))

    assert outcome.error is not None
    assert outcome.error.code == "strategy_exception", outcome.error
    assert outcome.error.line == marker_line(code, "MARK_DIV"), outcome.error
    assert "ZeroDivisionError" in outcome.error.message, outcome.error
    assert outcome.candles_sent == 5
    await assert_server_serves(port)


@pytest.mark.parametrize(
    ("name", "marker"),
    [("err_import_requests", "MARK_IMPORT"), ("err_import_os", "MARK_IMPORT")],
)
async def test_forbidden_imports_are_import_not_allowed(port: int, name: str, marker: str) -> None:
    code = load_tester(name)
    outcome = await run_strategy(port, code, generated_candles(2))

    assert outcome.error is not None
    assert outcome.error.code == "import_not_allowed", outcome.error
    assert outcome.error.line == marker_line(code, marker), outcome.error
    assert outcome.error.hint, outcome.error
    await assert_server_serves(port)


async def test_buy_with_two_sizes_is_order_args(port: int) -> None:
    code = load_tester("err_two_sizes")
    outcome = await run_strategy(port, code, generated_candles(2))

    assert outcome.error is not None
    assert outcome.error.code == "order_args", outcome.error
    assert outcome.error.line == marker_line(code, "MARK_ORDER"), outcome.error
    assert "exactly one" in (outcome.error.hint or ""), outcome.error
    await assert_server_serves(port)


SYNTAX_BAD = """from pt_sdk import Context, Strategy


class SyntaxBad(Strategy):
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        if ctx.position == 0  # MARK_SYNTAX
            ctx.buy(percent=10)
"""


async def test_syntax_error_is_strategy_syntax(port: int) -> None:
    code = SYNTAX_BAD
    outcome = await run_strategy(port, code, [])

    assert outcome.error is not None
    assert outcome.error.code == "strategy_syntax", outcome.error
    assert outcome.error.line == marker_line(code, "MARK_SYNTAX"), outcome.error
    await assert_server_serves(port)


async def test_unknown_param_name_is_strategy_params(port: int) -> None:
    outcome = await run_strategy(port, load_tester("params_ok"), [], params={"fsat": 10})

    assert outcome.error is not None
    assert outcome.error.code == "strategy_params", outcome.error
    await assert_server_serves(port)


async def test_wrong_param_type_is_strategy_params(port: int) -> None:
    outcome = await run_strategy(port, load_tester("params_ok"), [], params={"fast": "10"})

    assert outcome.error is not None
    assert outcome.error.code == "strategy_params", outcome.error
    await assert_server_serves(port)


async def test_float_default_accepts_int_and_int_default_rejects_float(port: int) -> None:
    ok = await run_strategy(port, load_tester("params_ok"), [], params={"ratio": 2})
    assert ok.error is None, ok.error
    assert ok.ready is not None and ok.ready.params["ratio"] == 2.0

    bad = await run_strategy(port, load_tester("trailing_exit"), [], params={"trail_bps": 5.5})
    assert bad.error is not None and bad.error.code == "strategy_params", bad.error


# Check 3 and AC3: limits ----------------------------------------------------------------------


async def test_infinite_loop_stops_within_timeout_plus_500ms(port: int) -> None:
    limit_ms = 500
    outcome = await run_strategy(
        port,
        load_tester("infinite_loop"),
        generated_candles(1),
        limits={"candle_timeout_ms": limit_ms},
    )

    assert outcome.error is not None
    assert outcome.error.code == "strategy_timeout", outcome.error
    assert outcome.latencies_ms[0] < limit_ms + 500, outcome.latencies_ms
    await assert_server_serves(port)


@pytest.mark.skipif(WINDOWS, reason="RLIMIT_AS is not available on Windows; covered by Docker")
async def test_two_gb_allocation_is_strategy_memory(port: int) -> None:
    outcome = await run_strategy(port, load_tester("memory_2gb"), generated_candles(1))

    assert outcome.error is not None
    assert outcome.error.code == "strategy_memory", outcome.error
    await assert_server_serves(port)


# Check 4: determinism (AC4) -------------------------------------------------------------------


async def test_random_same_seed_same_intents_other_seed_differs(port: int) -> None:
    code = load_tester("random_seeded")
    candles = generated_candles(300)
    first = await run_strategy(port, code, candles, seed=7)
    again = await run_strategy(port, code, candles, seed=7)
    other = await run_strategy(port, code, candles, seed=8)

    for outcome in (first, again, other):
        assert outcome.error is None, outcome.error
    assert all_intents(first), "no intents to compare"
    assert all_intents(first) == all_intents(again)
    assert all_intents(first) != all_intents(other)


# Check 5: no look-ahead (AC5) -----------------------------------------------------------------


@pytest.mark.parametrize(("max_lookback", "window"), [(500, 500), (50, 50)])
async def test_arrays_and_df_end_at_current_candle(
    port: int, max_lookback: int, window: int
) -> None:
    candles = generated_candles(200)
    outcome = await run_strategy(
        port,
        load_tester("lookahead_probe"),
        candles,
        limits={"max_lookback": max_lookback},
        simulate=False,
    )

    assert outcome.error is None, outcome.error
    logs = [line for order in outcome.orders for line in order.logs]
    assert len(logs) == 200
    for index, (candle, line) in enumerate(zip(candles, logs, strict=True)):
        n, close, index_iso, time_ms, rows, df_close = line.split("|")
        assert int(n) == min(index + 1, window), line
        assert float(close) == candle.c, line
        assert index_iso == pd.Timestamp(candle.t, unit="ms", tz="UTC").isoformat(), line
        assert int(time_ms) == candle.t, line
        assert int(rows) == min(index + 1, window), line
        assert float(df_close) == candle.c, line


# Check 6: print does not break the protocol ---------------------------------------------------


async def test_print_in_strategy_does_not_break_protocol(port: int) -> None:
    outcome = await run_strategy(port, load_tester("print_noise"), generated_candles(10))

    assert outcome.error is None, outcome.error
    assert len(outcome.orders) == 10
    intents = all_intents(outcome)
    assert [(i["side"], i["quote_order_qty"]) for i in intents] == [("BUY", "10")]


# Check 7: state and log -----------------------------------------------------------------------


async def test_state_persists_and_log_is_capped_at_200(port: int) -> None:
    outcome = await run_strategy(port, load_tester("state_log"), generated_candles(260))

    assert outcome.error is None, outcome.error
    logs = [line for order in outcome.orders for line in order.logs]
    assert len(logs) == 200
    assert logs[0] == "bar 1" and logs[-1] == "bar 200"
    fired = [i for i, order in enumerate(outcome.orders, start=1) if order.intents]
    assert fired == [250], fired


# Check 8: guide ------------------------------------------------------------------------------


def test_guide_is_under_2500_words_and_every_ctx_name_exists() -> None:
    text = GUIDE_PATH.read_text(encoding="utf-8")
    assert len(text.split()) < 2500, len(text.split())
    names = sorted(set(re.findall(r"ctx\.([A-Za-z_]\w*)", text)))
    missing = [n for n in names if not (hasattr(Context, n) or n in Context.__annotations__)]
    assert not missing, missing
