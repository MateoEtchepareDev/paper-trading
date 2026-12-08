"""The built-in driver (F32, agent-mode.md section 4): a session's wake-ups are answered by the
model the person configured. Each wake takes a slot of the model queue, reads the session briefing,
runs a tool loop over the session's own tools, and ends with a decision or a journaled reason.

The state of a wake lives on the session (`thinking`), so a restart can journal the wake that was
interrupted. Caps and failures are counted from the journal, so they survive a restart.
"""

import asyncio
import contextlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any

from papertrading.application.agent_run import AgentRun
from papertrading.application.agents import AgentService
from papertrading.application.briefing import BriefingService
from papertrading.application.model_settings import ModelSettings, ModelSettingsService
from papertrading.application.ports import (
    TIMEFRAME_MS,
    AgentStore,
    ModelError,
    ModelMessage,
    ToolCall,
    ToolSpec,
)
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.domain.agent.builtin import (
    AGENT_TOOLS,
    DETAILS,
    FAILURE_CODES,
    FAILURES_BEFORE_PAUSE,
    MAX_TOOL_CALLS,
    PROMPT_VERSION,
    REMINDER,
    REPLY_TOKENS,
    TOOL_NAMES,
    CallNote,
    briefing_tokens,
    caps_hit,
    failures_in_a_row,
    short_arguments,
)
from papertrading.domain.agent.journal import DecisionInput
from papertrading.domain.agent.session import (
    DRIVER_BUILTIN,
    PauseReason,
    utc_day_start,
)
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.models import OrderSource, OrderType, Side

MAX_SKIP_WAIT_S = 600.0
JOURNAL_TOOL_CHARS = 2_000
_SCHEMAS: dict[str, Mapping[str, Any]] = {name: schema for name, _, schema in AGENT_TOOLS}
_SPECS = tuple(ToolSpec(name, text, schema) for name, text, schema in AGENT_TOOLS)
_ORDER_TYPES = {t.value.lower(): t for t in OrderType}


class _ToolError(Exception):
    def __init__(self, code: str, message: str, hint: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


@dataclass
class _Wake:
    run: AgentRun
    model: str
    budget: int
    started: float
    clock: Callable[[], float] = time.monotonic
    notes: list[CallNote] = field(default_factory=list[CallNote])
    model_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tools_used: int = 0

    def elapsed_ms(self) -> int:
        return int((self.clock() - self.started) * 1000)

    def journal_tools(self) -> str:
        text = json.dumps([note.as_dict() for note in self.notes])
        return text[:JOURNAL_TOOL_CHARS]


def _user_text(instructions: str | None, briefing: str) -> str:
    return f"Instructions:\n{instructions or 'none'}\n\nSession briefing:\n{briefing}"


def _skip(code: str, detail: str) -> DecisionInput:
    return DecisionInput(
        action="skipped",
        reasoning=f"{code}: {detail}",
        confidence=None,
        next_check=None,
        model=None,
        tokens_in=None,
        tokens_out=None,
    )


def _model_label(settings: ModelSettings) -> str:
    return f"{settings.provider}:{settings.model}@{settings.host()} prompt {PROMPT_VERSION}"[:120]


def _not_set(code: str, message: str, hint: str) -> DomainError:
    return DomainError(ErrorInfo(code=code, message=message, hint=hint, location="model"))


def _check_arguments(name: str, args: Mapping[str, Any]) -> None:
    schema = _SCHEMAS[name]
    properties: Mapping[str, Any] = schema.get("properties", {})
    for key in args:
        if key not in properties:
            raise _ToolError(
                "unknown_argument",
                f"{key} is not an argument of {name}",
                "the session is implied; use only the arguments in the tool schema",
            )
    for key in schema.get("required", []):
        if key not in args:
            raise _ToolError("missing_argument", f"{key} is required", f"give {key}")


def _text_arg(args: Mapping[str, Any], name: str) -> str | None:
    value = args.get(name)
    return None if value is None else str(value)


def _decimal_arg(args: Mapping[str, Any], name: str) -> Decimal | None:
    raw = args.get(name)
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except InvalidOperation:
        raise _ToolError("invalid_argument", f"{name} must be a number", "give a number") from None


def _enum_arg(args: Mapping[str, Any], name: str, members: Mapping[str, Any]) -> Any:
    raw = str(args.get(name, "")).lower()
    if raw not in members:
        raise _ToolError(
            "invalid_argument", f"{name} must be one of {', '.join(members)}", f"give {name}"
        )
    return members[raw]


def _from_domain(exc: DomainError) -> _ToolError:
    return _ToolError(exc.info.code, exc.info.message, exc.info.hint or "")


class AgentRunner:
    def __init__(
        self,
        agents: AgentService,
        briefing: BriefingService,
        trading: Trading,
        store: AgentStore,
        settings: ModelSettingsService,
        clock: Callable[[], int],
        prompt: str,
        monotonic: Callable[[], float] = time.monotonic,
        wait_cap_s: float = MAX_SKIP_WAIT_S,
    ) -> None:
        self._agents = agents
        self._briefing = briefing
        self._trading = trading
        self._store = store
        self._settings = settings
        self._clock = clock
        self._prompt = prompt
        self._monotonic = monotonic
        self._wait_cap_s = wait_cap_s
        self._gates: dict[str, tuple[int, asyncio.Semaphore]] = {}
        self._active: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    # The driver seen by AgentService

    def require(self) -> None:
        settings = self._settings.current()
        if not settings.ready():
            raise _not_set(
                "model_not_set", "No model is set.", "set the model in Settings (person only)"
            )
        if not settings.builtin_enabled:
            raise _not_set(
                "builtin_disabled",
                "Built-in agents are turned off.",
                "the person turns them on in Settings",
            )
        if self._settings.key_missing():
            raise _not_set(
                "model_key_missing",
                "This provider needs an API key.",
                "set the API key in Settings (person only)",
            )

    def usable(self) -> bool:
        try:
            self.require()
        except DomainError:
            return False
        return True

    def wakeup(self, agent_id: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if agent_id in self._active:
            return
        self._active.add(agent_id)
        task = loop.create_task(self._drain(agent_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def settle(self) -> None:
        """Wait until every queued wake has finished (used by tests and by close)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def status(self, agent_id: str) -> dict[str, object] | None:
        """The built-in figures of one session: today's calls and tokens against the caps, the
        last latency and the model failures in a row."""
        record = self._store.load(agent_id)
        if record is None or record.config.driver != DRIVER_BUILTIN:
            return None
        settings = self._settings.current()
        day = utc_day_start(self._clock())
        calls, tokens = self._store.builtin_usage(day, agent_id)
        rows = self._store.decisions(agent_id, FAILURES_BEFORE_PAUSE, 0)
        last = next((r.latency_ms for r in rows if r.latency_ms is not None), None)
        return {
            "driver": record.config.driver,
            "model": settings.model,
            "model_host": settings.host(),
            "calls_today": calls,
            "tokens_today": tokens,
            "call_cap": record.config.call_cap,
            "token_cap": record.config.token_cap,
            "last_latency_ms": last,
            "failures_in_row": failures_in_a_row(_codes(rows)),
        }

    # The wake cycle

    async def _drain(self, agent_id: str) -> None:
        try:
            while True:
                run = self._agents.live_run(agent_id)
                if run is None or not run.wake_ready():
                    break
                await self._one(run)
        finally:
            self._active.discard(agent_id)

    def _gate(self, settings: ModelSettings) -> asyncio.Semaphore:
        key = settings.base_url or ""
        current = self._gates.get(key)
        if current is None or current[0] != settings.max_concurrent:
            current = (settings.max_concurrent, asyncio.Semaphore(settings.max_concurrent))
            self._gates[key] = current
        return current[1]

    async def _one(self, run: AgentRun) -> None:
        settings = self._settings.current()
        if not self.usable():
            if run.wake_ready():
                await run.close_wake(
                    _skip("model_not_set", "the model is no longer set"), self._clock()
                )
            return
        wait = min(TIMEFRAME_MS[run.config.timeframe] / 1000, self._wait_cap_s)
        gate = self._gate(settings)
        try:
            await asyncio.wait_for(gate.acquire(), wait)
        except TimeoutError:
            if run.wake_ready():
                detail = f"busy for more than {wait:.0f} s; the next wake brings a new briefing"
                await run.close_wake(_skip("model_busy", detail), self._clock())
            return
        try:
            if await self._capped(run, settings):
                return
            if await run.begin_wake():
                await self._answer(run, settings)
        finally:
            gate.release()

    async def _capped(self, run: AgentRun, settings: ModelSettings) -> bool:
        now = self._clock()
        day = utc_day_start(now)
        calls, tokens = self._store.builtin_usage(day, run.agent_id)
        if caps_hit(calls, tokens, run.config.call_cap, run.config.token_cap):
            detail = f"the session cap is reached ({calls} calls, {tokens} tokens today)"
            await run.pause(PauseReason.CAPS, now, detail)
            return True
        calls, tokens = self._store.builtin_usage(day, None)
        if caps_hit(calls, tokens, settings.calls_per_day, settings.tokens_per_day):
            detail = f"the app cap is reached ({calls} calls, {tokens} tokens today)"
            await run.pause(PauseReason.CAPS, now, detail)
            return True
        return False

    async def _answer(self, run: AgentRun, settings: ModelSettings) -> None:
        wake = _Wake(
            run=run,
            model=_model_label(settings),
            budget=briefing_tokens(settings.context),
            started=self._monotonic(),
            clock=self._monotonic,
        )
        try:
            await self._converse(wake, settings)
        except Exception as exc:  # a wake never stays thinking: it is journaled
            await self._end(wake, "internal", type(exc).__name__)

    async def _converse(self, wake: _Wake, settings: ModelSettings) -> None:
        run = wake.run
        config = run.config
        deadline = wake.started + config.wake_timeout_s
        try:
            briefing = await self._briefing_text(wake, None)
        except _ToolError as exc:
            await self._end(wake, "briefing", f"{exc.code}: {exc.message}")
            return
        messages = [
            ModelMessage("system", self._prompt),
            ModelMessage("user", _user_text(config.instructions, briefing)),
        ]
        client = self._settings.client()
        reminded = False
        while True:
            if not run.live:
                await self._end(wake, "stopped", "the session stopped during the wake")
                return
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                await self._end(wake, "timeout", f"the wake ran past {config.wake_timeout_s} s")
                return
            wake.model_calls += 1
            try:
                reply = await asyncio.wait_for(
                    client.chat(messages, _SPECS, REPLY_TOKENS), remaining
                )
            except TimeoutError:
                await self._end(wake, "timeout", f"the wake ran past {config.wake_timeout_s} s")
                return
            except ModelError as exc:
                await self._end(wake, exc.code, exc.message)
                return
            wake.tokens_in += reply.tokens_in
            wake.tokens_out += reply.tokens_out
            if not reply.tool_calls:
                if reminded:
                    await self._end(wake, "no_decide", "the model ended the wake without decide")
                    return
                reminded = True
                messages.append(ModelMessage("assistant", reply.text))
                messages.append(ModelMessage("user", REMINDER))
                continue
            messages.append(ModelMessage("assistant", reply.text, tool_calls=reply.tool_calls))
            for call in reply.tool_calls:
                if wake.tools_used >= MAX_TOOL_CALLS:
                    await self._end(wake, "tool_limit", f"more than {MAX_TOOL_CALLS} tool calls")
                    return
                wake.tools_used += 1
                result = await self._call(wake, call)
                if result is None:
                    return
                if wake.tools_used == MAX_TOOL_CALLS - 1:
                    # decide counts toward the limit: say so while it can still be called
                    result += "\n(1 tool call left in this wake: call decide now.)"
                messages.append(
                    ModelMessage("tool", result, tool_call_id=call.id, tool_name=call.name)
                )

    async def _call(self, wake: _Wake, call: ToolCall) -> str | None:
        """The text the model gets back, or None once the decision is logged."""
        short = short_arguments(call.arguments)
        try:
            if call.name == "decide":
                await self._decide(wake, call.arguments)
                return None
            text = await self._tool(wake, call)
            wake.notes.append(CallNote(call.name, short, "ok"))
            return text
        except _ToolError as err:
            wake.notes.append(CallNote(call.name, short, err.code))
            return f"error {err.code}: {err.message}. Hint: {err.hint}"

    async def _tool(self, wake: _Wake, call: ToolCall) -> str:
        name = call.name
        if name not in TOOL_NAMES:
            raise _ToolError("unknown_tool", f"there is no tool {name}", "use a listed tool")
        _check_arguments(name, call.arguments)
        if name == "get_briefing":
            detail = _text_arg(call.arguments, "detail")
            if detail is not None and detail not in DETAILS:
                raise _ToolError("invalid_argument", "detail is not a section", f"use {DETAILS}")
            return await self._briefing_text(wake, detail)
        if name == "place_order":
            return await self._place(wake, call.arguments)
        if name == "cancel_order":
            order_id = _enum_int(call.arguments)
            try:
                await self._agents.cancel(wake.run.agent_id, order_id)
            except DomainError as exc:
                raise _from_domain(exc) from None
            return f"cancelled order {order_id}"
        status = _text_arg(call.arguments, "status") or "open"
        try:
            orders = await self._agents.orders(wake.run.agent_id, status, None, 10, 0)
        except DomainError as exc:
            raise _from_domain(exc) from None
        if not orders:
            return f"no {status} orders"
        return "\n".join(
            f"order {o.order_id} {o.symbol} {o.side} {o.type} {o.status} "
            f"qty {o.orig_qty} price {o.price if o.price is not None else '-'}"
            for o in orders
        )

    async def _briefing_text(self, wake: _Wake, detail: str | None) -> str:
        try:
            result = await self._briefing.for_session(
                self._agents, wake.run.agent_id, detail, wake.budget
            )
        except DomainError as exc:
            raise _from_domain(exc) from None
        text = str(result.payload()["text"])
        await self._agents.note_briefing(wake.run.agent_id, text)
        return text

    async def _place(self, wake: _Wake, args: Mapping[str, Any]) -> str:
        symbol = str(args.get("symbol", "")).upper()
        if symbol not in wake.run.config.symbols:
            raise _ToolError(
                "symbol_not_in_session",
                f"{symbol} is not a symbol of this session",
                f"trade only {', '.join(wake.run.config.symbols)}",
            )
        request = PlaceArgs(
            symbol=symbol,
            side=_enum_arg(args, "side", {"buy": Side.BUY, "sell": Side.SELL}),
            type=_enum_arg(args, "type", _ORDER_TYPES),
            quantity=_decimal_arg(args, "quantity"),
            quote=_decimal_arg(args, "quote"),
            price=_decimal_arg(args, "price"),
            stop=_decimal_arg(args, "stop"),
            source=OrderSource.LLM,
            agent_id=wake.run.agent_id,
        )
        try:
            orders = await self._trading.place(request)
        except DomainError as exc:
            raise _from_domain(exc) from None
        return "; ".join(f"order {o.order_id} {o.symbol} {o.status}" for o in orders)

    async def _decide(self, wake: _Wake, args: Mapping[str, Any]) -> None:
        _check_arguments("decide", args)
        try:
            data = self._agents.decision_input(
                str(args.get("action", "")),
                str(args.get("reasoning", "")),
                _text_arg(args, "confidence"),
                _text_arg(args, "next_check"),
                wake.model,
                wake.tokens_in,
                wake.tokens_out,
            )
        except DomainError as exc:
            raise _from_domain(exc) from None
        wake.notes.append(CallNote("decide", short_arguments(args), "ok"))
        data = replace(
            data,
            latency_ms=wake.elapsed_ms(),
            model_calls=wake.model_calls,
            tool_calls=wake.journal_tools(),
        )
        try:
            await self._agents.log_decision(wake.run.agent_id, data)
        except DomainError as exc:
            raise _from_domain(exc) from None

    async def _end(self, wake: _Wake, code: str, detail: str) -> None:
        """Journal a wake that ends without a decision, and pause after repeated failures."""
        reasoning = f"{code}: {detail}"[:600]
        data = DecisionInput(
            action="no_decision",
            reasoning=reasoning,
            confidence=None,
            next_check=None,
            model=wake.model,
            tokens_in=wake.tokens_in,
            tokens_out=wake.tokens_out,
            latency_ms=wake.elapsed_ms(),
            model_calls=wake.model_calls,
            tool_calls=wake.journal_tools(),
        )
        now = self._clock()
        await wake.run.close_wake(data, now)
        if code in FAILURE_CODES:
            rows = self._store.decisions(wake.run.agent_id, FAILURES_BEFORE_PAUSE, 0)
            streak = failures_in_a_row(_codes(rows))
            if streak >= FAILURES_BEFORE_PAUSE:
                detail = f"{streak} model failures in a row"
                await wake.run.pause(PauseReason.MODEL_FAILURES, now, detail)


def _codes(rows: list[Any]) -> list[str]:
    return [r.reasoning.split(":", 1)[0] if r.action == "no_decision" else "decision" for r in rows]


def _enum_int(args: Mapping[str, Any]) -> int:
    try:
        return int(args.get("order_id"))  # pyright: ignore[reportArgumentType]
    except (TypeError, ValueError):
        raise _ToolError(
            "invalid_argument", "order_id must be a whole number", "give order_id"
        ) from None
