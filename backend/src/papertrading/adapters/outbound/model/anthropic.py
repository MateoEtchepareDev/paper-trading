"""Anthropic `POST /v1/messages` with tool_use and tool_result blocks."""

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

API_VERSION = "2023-06-01"


def messages_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    return f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"


def _convert(messages: Sequence[ModelMessage]) -> tuple[str, list[dict[str, Any]]]:
    """The system text, and the turns. Tool results of one reply share one user turn."""
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    turns: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            continue
        if message.role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id or "",
                "content": message.content,
            }
            last = turns[-1] if turns else None
            if last is not None and last["role"] == "user" and isinstance(last["content"], list):
                last["content"].append(block)
            else:
                turns.append({"role": "user", "content": [block]})
        elif message.role == "assistant" and message.tool_calls:
            content: list[dict[str, Any]] = []
            if message.content:
                content.append({"type": "text", "text": message.content})
            for call in message.tool_calls:
                content.append(
                    {
                        "type": "tool_use",
                        "id": call.id,
                        "name": call.name,
                        "input": dict(call.arguments),
                    }
                )
            turns.append({"role": "assistant", "content": content})
        else:
            turns.append({"role": message.role, "content": message.content})
    return system, turns


class AnthropicClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None,
        temperature: float,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = messages_url(base_url)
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
        system, turns = _convert(messages)
        body: dict[str, Any] = {
            "model": self._model,
            "max_tokens": max_tokens,
            "temperature": self._temperature,
            "system": system,
            "messages": turns,
            "tools": [
                {"name": t.name, "description": t.description, "input_schema": dict(t.parameters)}
                for t in tools
            ],
        }
        headers = {"anthropic-version": API_VERSION}
        if self._key:
            headers["x-api-key"] = self._key
        started = time.monotonic()
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as http:
            data = await post_json(http, self._url, body, headers, self._key)
        latency = int((time.monotonic() - started) * 1000)
        blocks: object = data.get("content")
        if not isinstance(blocks, list):
            raise ModelError("model_bad_reply", "the reply has no content blocks")
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in blocks:  # pyright: ignore[reportUnknownVariableType]
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":  # pyright: ignore[reportUnknownMemberType]
                texts.append(str(block.get("text") or ""))  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
            elif block.get("type") == "tool_use":  # pyright: ignore[reportUnknownMemberType]
                calls.append(
                    ToolCall(
                        id=str(block.get("id") or f"toolu_{len(calls)}"),  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
                        name=str(block.get("name") or ""),  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
                        arguments=arguments_of(block.get("input")),  # pyright: ignore[reportUnknownMemberType,reportUnknownArgumentType]
                    )
                )
        usage: object = data.get("usage")
        usage_map: dict[str, Any] = usage if isinstance(usage, dict) else {}  # pyright: ignore[reportUnknownVariableType]
        return ModelReply(
            text=strip_thinking("\n".join(texts)),
            tool_calls=tuple(calls),
            tokens_in=as_int(usage_map.get("input_tokens")),
            tokens_out=as_int(usage_map.get("output_tokens")),
            latency_ms=latency,
        )
