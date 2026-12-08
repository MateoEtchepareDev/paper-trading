"""Ollama's native `POST /api/chat` with tools. The native endpoint takes `options.num_ctx` per
request; Ollama's OpenAI-compatible endpoint ignores it, so prompts could be cut silently."""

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
        return {"role": "tool", "content": message.content, "tool_name": message.tool_name or ""}
    if message.role == "assistant" and message.tool_calls:
        return {
            "role": "assistant",
            "content": message.content,
            "tool_calls": [
                {"function": {"name": c.name, "arguments": dict(c.arguments)}}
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


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        context: int,
        temperature: float,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
        api_key: str | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/api/chat"
        self._key = api_key
        self._model = model
        self._context = context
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
            "stream": False,
            "think": False,
            "options": {
                "num_ctx": self._context,
                "temperature": self._temperature,
                "num_predict": max_tokens,
            },
        }
        started = time.monotonic()
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as http:
            # Ollama needs no key; one set here (an auth proxy in front) goes as a Bearer token
            # and is scrubbed from any error text, like the other adapters.
            headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
            data = await post_json(http, self._url, body, headers, self._key)
        latency = int((time.monotonic() - started) * 1000)
        message: object = data.get("message")
        if not isinstance(message, dict):
            raise ModelError("model_bad_reply", "the reply has no message")
        text = strip_thinking(str(message.get("content") or ""))  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
        calls: list[ToolCall] = []
        for index, raw in enumerate(message.get("tool_calls") or []):  # pyright: ignore[reportUnknownVariableType,reportUnknownMemberType,reportUnknownArgumentType]
            function: object = raw.get("function") if isinstance(raw, dict) else None  # pyright: ignore[reportUnknownMemberType,reportUnknownVariableType]
            if not isinstance(function, dict) or "name" not in function:
                raise ModelError("model_bad_reply", "a tool call has no name")
            calls.append(
                ToolCall(
                    id=f"ollama_{index}",
                    name=str(function["name"]),  # pyright: ignore[reportUnknownArgumentType]
                    arguments=arguments_of(function.get("arguments")),  # pyright: ignore[reportUnknownArgumentType]
                )
            )
        return ModelReply(
            text=text,
            tool_calls=tuple(calls),
            tokens_in=as_int(data.get("prompt_eval_count")),
            tokens_out=as_int(data.get("eval_count")),
            latency_ms=latency,
        )
