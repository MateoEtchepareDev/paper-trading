"""OpenAI-compatible `POST /v1/chat/completions` (LM Studio, vLLM, OpenRouter and others)."""

import json
import time
from collections.abc import Sequence
from typing import Any

import httpx

from papertrading.adapters.outbound.model.messages import (
    arguments_of,
    as_int,
    post_json,
    strip_thinking,
)
from papertrading.application.ports import (
    ModelError,
    ModelMessage,
    ModelReply,
    ToolCall,
    ToolSpec,
)


def _message(message: ModelMessage) -> dict[str, Any]:
    if message.role == "tool":
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id or "",
            "content": message.content,
        }
    if message.role == "assistant" and message.tool_calls:
        return {
            "role": "assistant",
            "content": message.content or None,
            "tool_calls": [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(dict(c.arguments))},
                }
                for c in message.tool_calls
            ],
        }
    return {"role": message.role, "content": message.content}


def _tool(spec: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": dict(spec.parameters),
        },
    }


def completions_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    return f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"


class OpenAICompatClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None,
        temperature: float,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = completions_url(base_url)
        self._model = model
        self._key = api_key
        self._temperature = temperature
        self._timeout = timeout_s
        self._transport = transport

    async def chat(
        self,
        messages: Sequence[ModelMessage],
        tools: Sequence[ToolSpec],
        max_tokens: int,
    ) -> ModelReply:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [_message(m) for m in messages],
            "tools": [_tool(t) for t in tools],
            "temperature": self._temperature,
            "max_tokens": max_tokens,
        }
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        started = time.monotonic()
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as http:
            data = await post_json(http, self._url, body, headers, self._key)
        latency = int((time.monotonic() - started) * 1000)
        choices: object = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ModelError("model_bad_reply", "the reply has no choices")
        message: object = choices[0].get("message")  # pyright: ignore[reportUnknownMemberType,reportUnknownVariableType]
        if not isinstance(message, dict):
            raise ModelError("model_bad_reply", "the reply has no message")
        text = strip_thinking(str(message.get("content") or ""))  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
        calls: list[ToolCall] = []
        for index, raw in enumerate(message.get("tool_calls") or []):  # pyright: ignore[reportUnknownVariableType,reportUnknownMemberType,reportUnknownArgumentType]
            function: object = raw.get("function") if isinstance(raw, dict) else None  # pyright: ignore[reportUnknownMemberType,reportUnknownVariableType]
            if not isinstance(function, dict) or "name" not in function:
                raise ModelError("model_bad_reply", "a tool call has no name")
            call_id = str(raw.get("id") or f"call_{index}")  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
            calls.append(
                ToolCall(
                    id=call_id,
                    name=str(function["name"]),  # pyright: ignore[reportUnknownArgumentType]
                    arguments=arguments_of(function.get("arguments")),  # pyright: ignore[reportUnknownArgumentType]
                )
            )
        usage: object = data.get("usage")
        usage_map: dict[str, Any] = usage if isinstance(usage, dict) else {}  # pyright: ignore[reportUnknownVariableType]
        return ModelReply(
            text=text,
            tool_calls=tuple(calls),
            tokens_in=as_int(usage_map.get("prompt_tokens")),
            tokens_out=as_int(usage_map.get("completion_tokens")),
            latency_ms=latency,
        )
