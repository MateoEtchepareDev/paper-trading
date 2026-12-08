"""F32 test support: the built-in runner over the F31 harness, a ScriptedModel that replays
scripted replies (and records the messages it was sent), and in-memory person settings."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from application.f31_support import Harness, build, request
from papertrading.application.agent_runner import AgentRunner
from papertrading.application.briefing import BriefingService
from papertrading.application.model_settings import ModelSettingsService
from papertrading.application.ports import ModelError, ModelMessage, ModelReply, ToolCall, ToolSpec
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService

D = Decimal
SECRET = "sk-test-SECRET-123"
BASE_URL = "http://model.test:11434"
PROMPT = "SYSTEM PROMPT v1 (test)"

Step = ModelReply | ModelError | Callable[[Sequence[ModelMessage]], Awaitable[ModelReply]]


class ScriptedModel:
    """Replays its steps in order, then `default`. Records every message list it was sent."""

    def __init__(self, *steps: Step, default: Step | None = None) -> None:
        self._steps = list(steps)
        self._default = default
        self.calls: list[list[ModelMessage]] = []
        self.tools_seen: list[list[str]] = []
        self.in_flight = 0
        self.peak = 0

    async def chat(
        self,
        messages: Sequence[ModelMessage],
        tools: Sequence[ToolSpec],
        max_tokens: int,
    ) -> ModelReply:
        self.calls.append(list(messages))
        self.tools_seen.append([t.name for t in tools])
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            step = self._steps.pop(0) if self._steps else self._default
            if step is None:
                raise AssertionError("the scripted model has no reply left")
            if isinstance(step, ModelError):
                raise step
            if isinstance(step, ModelReply):
                return step
            return await step(messages)
        finally:
            self.in_flight -= 1


_ids = iter(range(1, 10_000))


def call(name: str, **arguments: Any) -> ToolCall:
    return ToolCall(id=f"call_{next(_ids)}", name=name, arguments=arguments)


def decide(
    action: str = "hold",
    reasoning: str = "Waiting for a clearer trend before trading.",
    confidence: str = "0.6",
) -> ToolCall:
    return call("decide", action=action, reasoning=reasoning, confidence=confidence)


def reply(
    *calls: ToolCall, text: str = "", tokens_in: int = 120, tokens_out: int = 40
) -> ModelReply:
    return ModelReply(
        text=text, tool_calls=tuple(calls), tokens_in=tokens_in, tokens_out=tokens_out, latency_ms=9
    )


class PersonSettings:
    """The person-settings store of the app, in memory."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str) -> None:
        self.values[key] = value


class MemorySecrets:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str | None) -> None:
        if value:
            self.values[name] = value
        else:
            self.values.pop(name, None)


@dataclass
class Builtin:
    h: Harness
    runner: AgentRunner
    settings: ModelSettingsService
    model: ScriptedModel
    secrets: MemorySecrets
    person: PersonSettings
    trading: Trading
    briefing: BriefingService
    extra: dict[str, Any] = field(default_factory=dict[str, Any])

    async def close(self) -> None:
        await self.runner.close()
        await self.h.close()


def configure(
    settings: ModelSettingsService, provider: str = "ollama", enabled: bool = True
) -> None:
    settings.update(
        {
            "provider": provider,
            "base_url": BASE_URL,
            "model": "scripted-model",
            "builtin_enabled": enabled,
        }
    )


async def build_builtin(
    tmp_path: Path,
    model: ScriptedModel,
    *,
    provider: str = "ollama",
    enabled: bool = True,
    max_concurrent: int = 1,
    wait_cap_s: float = 60.0,
    monotonic: Callable[[], float] | None = None,
    api_key: str | None = None,
    configure_model: bool = True,
    initial: dict[str, Decimal] | None = None,
) -> Builtin:
    h = await build(tmp_path, initial=initial)
    core = Trading(h.paper, None, h.agents)
    briefing = BriefingService(core, WalletService(h.paper), h.clock.__call__)
    secrets = MemorySecrets()
    if api_key is not None:
        secrets.set("model_api_key", api_key)
    person = PersonSettings()

    def factory(_settings: Any, key: str | None) -> Any:
        return model

    settings = ModelSettingsService(person, secrets, factory)
    if configure_model:
        configure(settings, provider, enabled)
        if max_concurrent != 1:
            settings.update({"max_concurrent": max_concurrent})
    runner_args: dict[str, Any] = {"wait_cap_s": wait_cap_s}
    if monotonic is not None:
        runner_args["monotonic"] = monotonic
    runner = AgentRunner(
        h.agents,
        briefing,
        core,
        h.store,
        settings,
        h.clock.__call__,
        PROMPT,
        **runner_args,
    )
    h.agents.attach_driver(runner)
    return Builtin(h, runner, settings, model, secrets, person, core, briefing)


async def start_and_tick(
    b: Builtin,
    quote: str = "200",
    index: int = 600,
    settle: bool = True,
    **overrides: Any,
) -> str:
    view = await b.h.agents.start(request(quote, driver="builtin", **overrides))
    await b.h.tick(index)
    if settle:
        await b.runner.settle()
    return view.record.config.agent_id


async def wait_until(predicate: Callable[[], bool], rounds: int = 200) -> None:
    for _ in range(rounds):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")
