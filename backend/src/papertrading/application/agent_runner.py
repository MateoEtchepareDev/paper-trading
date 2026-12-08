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
from papertrading.application.supervisor import ChildRequest, Supervisor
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
    SUPERVISE_TOOLS,
    CallNote,
    briefing_tokens,
    caps_hit,
    failures_in_a_row,
    short_arguments,
)
from papertrading.domain.agent.journal import DecisionInput
from papertrading.domain.agent.limits import strategy_ref, whole_number
from papertrading.domain.agent.session import (
    DRIVER_BUILTIN,
    DRIVER_REBALANCE,
    KIND_SUPERVISE,
    PauseReason,
    utc_day_start,
)
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import OrderSource, OrderType, Side

MAX_SKIP_WAIT_S = 600.0
JOURNAL_TOOL_CHARS = 2_000
_SCHEMAS: dict[str, Mapping[str, Any]] = {name: schema for name, _, schema in AGENT_TOOLS}
_SPECS = tuple(ToolSpec(name, text, schema) for name, text, schema in AGENT_TOOLS)
_SUPERVISE_SCHEMAS: dict[str, Mapping[str, Any]] = {
    name: schema for name, _, schema in SUPERVISE_TOOLS
}
_SUPERVISE_SPECS = tuple(ToolSpec(name, text, schema) for name, text, schema in SUPERVISE_TOOLS)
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
    children_started: int = 0  # child starts that succeeded in this wake
    children_stopped: int = 0  # child stops that succeeded in this wake
    start_error: str | None = None  # the code of the last start_child failure, until one works
    stop_error: str | None = None  # the code of the last stop_child failure, until one works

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


def _kind_tools(kind: str) -> tuple[Mapping[str, Mapping[str, Any]], tuple[ToolSpec, ...]]:
    """The tool schemas and specs a session of this kind is offered."""
    if kind == KIND_SUPERVISE:
        return _SUPERVISE_SCHEMAS, _SUPERVISE_SPECS
    return _SCHEMAS, _SPECS


def _int_arg(args: Mapping[str, Any], name: str) -> int:
    if args.get(name) is None:
        raise _ToolError("invalid_argument", f"{name} must be a whole number", f"give {name}")
    try:
        return whole_number(name, args[name])
    except DomainError as exc:
        raise _from_domain(exc) from None


def _opt_int_arg(args: Mapping[str, Any], name: str) -> int | None:
    return None if args.get(name) is None else _int_arg(args, name)


def _bool_arg(args: Mapping[str, Any], name: str) -> bool:
    """true or false as the model writes it; "false" is false, not the text's truth."""
    raw = args.get(name)
    if raw is None or raw is False:
        return False
    if raw is True:
        return True
    if isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
        return raw.strip().lower() == "true"
    raise _ToolError(
        "invalid_argument", f"{name} must be true or false", f"give {name} as true or false"
    )


def _safe_short(arguments: Mapping[str, Any]) -> str:
    try:
        return short_arguments(arguments)
    except Exception:  # the journal line is a courtesy; a wake never fails on it
        return "unreadable arguments"


def _check_arguments(name: str, args: Mapping[str, Any], schemas: Mapping[str, Any]) -> None:
    schema = schemas[name]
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


def _failed(wake: _Wake, name: str, short: str, code: str, message: str, hint: str) -> str:
    """The model's tool call failed: journal the code and say why, so the model can retry."""
    wake.notes.append(CallNote(name, short, code))
    return f"error {code}: {message}. Hint: {hint}"


_NEEDS_START = frozenset({"start", "switch", "retune"})
_NEEDS_STOP = frozenset({"stop", "switch", "retune"})


def _check_supervise_action(wake: _Wake, action: str) -> None:
    """A decision that starts or stops a child must follow a child start or stop in this wake;
    otherwise the decision would journal a change that never happened."""
    if action in _NEEDS_START and wake.children_started == 0:
        hint = (
            f"start_child failed: {wake.start_error}"
            if wake.start_error
            else "call start_child in this wake first, then decide"
        )
        raise _ToolError("no_child_started", f"{action} needs a child started in this wake", hint)
    if action in _NEEDS_STOP and wake.children_stopped == 0:
        hint = (
            f"stop_child failed: {wake.stop_error}"
            if wake.stop_error
            else "call stop_child in this wake first (the child must be past min_run_hours)"
        )
        raise _ToolError("no_child_stopped", f"{action} needs a child stopped in this wake", hint)


def _child_request(args: Mapping[str, Any]) -> ChildRequest:
    quote = _decimal_arg(args, "quote")
    if quote is None:
        raise _ToolError("missing_argument", "quote is required", "give quote")
    params = args.get("params") or {}
    if not isinstance(params, dict):
        raise _ToolError(
            "invalid_argument", "params must be an object of parameter values", "fix params"
        )
    stops = RiskStops(
        stop_loss_pct=_decimal_arg(args, "stop_loss_pct"),
        take_profit_pct=_decimal_arg(args, "take_profit_pct"),
    )
    name, version = strategy_ref(str(args.get("strategy") or ""), _opt_int_arg(args, "version"))
    return ChildRequest(
        strategy=name,
        version=version,
        quote=quote,
        symbol=_text_arg(args, "symbol"),
        params=dict(params),  # pyright: ignore[reportUnknownArgumentType]
        stops=stops,
    )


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
        supervisor: Supervisor | None = None,
        supervise_prompt: str | None = None,
    ) -> None:
        self._agents = agents
        self._briefing = briefing
        self._trading = trading
        self._store = store
        self._settings = settings
        self._clock = clock
        self._prompt = prompt
        self._supervisor = supervisor
        self._supervise_prompt = supervise_prompt or prompt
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
        if run.config.driver == DRIVER_REBALANCE:
            await self._rebalance_wake(run)
            return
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

    async def _rebalance_wake(self, run: AgentRun) -> None:
        """A bot.rebalance session's wake: no model; the planner decides and the decision is
        journaled with its reason."""
        if not await run.begin_wake():
            return
        now = self._clock()
        try:
            data = await run.rebalance_step(now)
        except Exception as exc:  # a wake never stays thinking: it is journaled
            data = _skip("internal", type(exc).__name__)
        await run.close_wake(data, self._clock())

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
        system = self._supervise_prompt if config.kind == KIND_SUPERVISE else self._prompt
        messages = [
            ModelMessage("system", system),
            ModelMessage("user", _user_text(config.instructions, briefing)),
        ]
        _, specs = _kind_tools(config.kind)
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
                    client.chat(messages, specs, REPLY_TOKENS), remaining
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
        short = _safe_short(call.arguments)
        try:
            if call.name == "decide":
                await self._decide(wake, call.arguments)
                return None
            text = await self._tool(wake, call)
            wake.notes.append(CallNote(call.name, short, "ok"))
            return text
        except _ToolError as err:
            return _failed(wake, call.name, short, err.code, err.message, err.hint)
        except DomainError as err:
            info = err.info
            return _failed(wake, call.name, short, info.code, info.message, info.hint or "")
        except Exception:  # arguments of any type become a tool error, never a failed wake
            return _failed(
                wake,
                call.name,
                short,
                "invalid_argument",
                f"the arguments of {call.name} could not be used",
                "send each argument as its schema says: whole numbers, decimals, text, "
                "true or false, and an object for params",
            )

    async def _tool(self, wake: _Wake, call: ToolCall) -> str:
        name = call.name
        kind = wake.run.config.kind
        schemas, _ = _kind_tools(kind)
        if name not in schemas:
            raise _ToolError("unknown_tool", f"there is no tool {name}", "use a listed tool")
        _check_arguments(name, call.arguments, schemas)
        if name == "get_briefing":
            detail = _text_arg(call.arguments, "detail")
            if detail is not None and detail not in DETAILS:
                raise _ToolError("invalid_argument", "detail is not a section", f"use {DETAILS}")
            return await self._briefing_text(wake, detail)
        if kind == KIND_SUPERVISE:
            return await self._supervise_tool(wake, name, call.arguments)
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

    async def _supervise_tool(self, wake: _Wake, name: str, args: Mapping[str, Any]) -> str:
        """The supervisor's own tools: its children and the backtests of its strategies."""
        if self._supervisor is None:
            raise _ToolError("unavailable", "supervision is not available", "use a trade session")
        agent_id = wake.run.agent_id
        if name == "start_child":
            return await self._start_child(wake, args)
        if name == "stop_child":
            run_id = str(args.get("run_id", ""))
            close = _bool_arg(args, "close")
            try:
                result = await self._supervisor.stop_child(agent_id, run_id, close)
            except DomainError as exc:
                wake.stop_error = exc.info.code
                raise _from_domain(exc) from None
            wake.children_stopped += 1
            wake.stop_error = None
            released = ", ".join(f"{v} {a}" for a, v in sorted(result.released.items()))
            return f"stopped {run_id}; returned to your balance: {released or 'nothing'}"
        if name == "get_backtest":
            strategy = str(args.get("strategy", ""))
            version = _int_arg(args, "version")
            try:
                summary = await self._supervisor.backtest(agent_id, strategy, version)
            except DomainError as exc:
                raise _from_domain(exc) from None
            return ", ".join(f"{k} {v}" for k, v in summary.items())
        views = await self._supervisor.children(agent_id)
        if not views:
            return "no child runs"
        return "\n".join(
            f"{v.record.config.run_id} {v.record.config.label} {v.record.state.status} "
            f"params {dict(v.record.config.params) or 'defaults'} P&L {v.performance.return_pct}%"
            for v in views
        )

    async def _start_child(self, wake: _Wake, args: Mapping[str, Any]) -> str:
        if self._supervisor is None:
            raise _ToolError("unavailable", "supervision is not available", "use a trade session")
        try:
            request = _child_request(args)
            view = await self._supervisor.start_child(wake.run.agent_id, request)
        except _ToolError as exc:
            wake.start_error = exc.code
            raise
        except DomainError as exc:
            wake.start_error = exc.info.code
            raise _from_domain(exc) from None
        wake.children_started += 1
        wake.start_error = None
        config = view.record.config
        return (
            f"child {config.run_id} started: {config.label} on {config.symbol}, reserved "
            f"{config.start_quote} {config.quote_asset}"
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
        kind = wake.run.config.kind
        schemas, _ = _kind_tools(kind)
        _check_arguments("decide", args, schemas)
        action = str(args.get("action", ""))
        if kind == KIND_SUPERVISE:
            _check_supervise_action(wake, action)
        try:
            data = self._agents.decision_input(
                str(args.get("action", "")),
                str(args.get("reasoning", "")),
                _text_arg(args, "confidence"),
                _text_arg(args, "next_check"),
                wake.model,
                wake.tokens_in,
                wake.tokens_out,
                kind,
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
