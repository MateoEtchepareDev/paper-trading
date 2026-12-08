"""Helpers the three model adapters share: thinking text, error mapping and the key scrub. A
model error never carries the API key or the full URL."""

import json
import re
from typing import Any

import httpx

from papertrading.application.ports import ModelError

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)
_OPEN_THINK = re.compile(r"<think>.*\Z", re.DOTALL)
_MAX_ERROR = 300


def strip_thinking(text: str) -> str:
    """Remove `<think>` blocks; an unclosed one runs to the end of the reply."""
    return _OPEN_THINK.sub("", _THINK.sub("", text)).strip()


def scrub(text: str, secret: str | None) -> str:
    cleaned = text.replace(secret, "***") if secret else text
    return cleaned[:_MAX_ERROR]


def arguments_of(raw: object) -> dict[str, Any]:
    """Tool arguments as a dict: providers send an object (Ollama, Anthropic) or a JSON string
    (OpenAI)."""
    value: object = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw or "{}")
        except json.JSONDecodeError:
            raise ModelError("model_bad_reply", "tool arguments are not JSON") from None
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ModelError("model_bad_reply", "tool arguments are not an object")
    return {str(k): v for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType,reportUnknownArgumentType]


def _provider_message(response: httpx.Response) -> str:
    try:
        data: object = response.json()
    except ValueError:
        return ""
    error: object = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        error = error.get("message")  # pyright: ignore[reportUnknownMemberType]
    return str(error) if error else ""


def http_error(response: httpx.Response, secret: str | None) -> ModelError:
    status = response.status_code
    if status >= 500:
        return ModelError("model_unreachable", f"the model server answered HTTP {status}")
    detail = _provider_message(response)
    message = f"the model refused the request (HTTP {status})"
    if detail:
        message += f": {detail}"
    return ModelError("model_refused", scrub(message, secret))


async def post_json(
    http: httpx.AsyncClient,
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    secret: str | None,
) -> dict[str, Any]:
    """POST a JSON body and return the JSON object of the reply, or raise a ModelError."""
    try:
        response = await http.post(url, json=body, headers=headers)
    except httpx.ConnectTimeout:
        raise ModelError("model_unreachable", "cannot connect to the model (timeout)") from None
    except httpx.TimeoutException:
        raise ModelError("model_timeout", "the model did not answer in time") from None
    except httpx.HTTPError as exc:
        raise ModelError(
            "model_unreachable", f"cannot reach the model ({type(exc).__name__})"
        ) from None
    if response.status_code >= 400:
        raise http_error(response, secret)
    try:
        data: object = response.json()
    except ValueError:
        raise ModelError("model_bad_reply", "the reply is not JSON") from None
    if not isinstance(data, dict):
        raise ModelError("model_bad_reply", "the reply is not a JSON object")
    return {str(k): v for k, v in data.items()}  # pyright: ignore[reportUnknownVariableType,reportUnknownArgumentType]


def as_int(value: object) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
