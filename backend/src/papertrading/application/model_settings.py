"""The model connection (F32, agent-mode.md section 9): person-only settings, the API key kept
apart in secrets.json, and the probe that tests a connection. The key is only read by `client`;
every view says `set` or `none` instead."""

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import Any, Protocol
from urllib.parse import urlparse

from papertrading.application.fee_settings import PersonSettingStore
from papertrading.application.ports import ModelClient, ModelError, ModelMessage, ToolSpec
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error

SETTINGS_KEY = "model_settings"
API_KEY_NAME = "model_api_key"
PROVIDERS = ("ollama", "openai_compatible", "anthropic")
PROBE_TIMEOUT_S = 120


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str | None) -> None: ...


ClientFactory = Callable[["ModelSettings", str | None], ModelClient]


@dataclass(frozen=True, slots=True)
class ModelSettings:
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    context: int = 16384
    temperature: float = 0.2
    timeout_s: float = 120.0
    max_concurrent: int = 1
    calls_per_day: int = 500
    tokens_per_day: int = 5_000_000
    builtin_enabled: bool = False

    def ready(self) -> bool:
        return bool(self.provider and self.base_url and self.model)

    def host(self) -> str:
        """The host and port of the endpoint, never the URL with its path."""
        if not self.base_url:
            return ""
        parsed = urlparse(self.base_url)
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.hostname or ''}{port}"


_RANGES: dict[str, tuple[float, float]] = {
    "context": (2048, 131072),
    "temperature": (0, 2),
    "timeout_s": (5, 600),
    "max_concurrent": (1, 8),
    "calls_per_day": (1, 100_000),
    "tokens_per_day": (1_000, 100_000_000),
}
_ALL = ("provider", "base_url", "model", "builtin_enabled", *_RANGES, "api_key")


def _number(name: str, raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise shape_error(name, f"{name} must be a number")
    try:
        return float(raw)
    except ValueError:
        raise shape_error(name, f"{name} must be a number") from None


def _check_base_url(raw: object) -> str:
    text = str(raw or "").strip().rstrip("/")
    if not text.startswith(("http://", "https://")) or len(text) > 300:
        raise shape_error("base_url", "base_url must start with http:// or https://")
    if "@" in text.split("://", 1)[1].split("/", 1)[0]:
        # user:pass@host would be stored and shown outside the key's protection
        raise shape_error("base_url", "base_url must not contain a user or password; use api_key")
    return text


def _check_model(raw: object) -> str:
    text = str(raw or "").strip()
    if not 1 <= len(text) <= 120:
        raise shape_error("model", "model must be a name of 1 to 120 characters")
    return text


def _validate(changes: Mapping[str, object]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, raw in changes.items():
        if name not in _ALL:
            raise shape_error(name, f"{name} is not a model setting")
        if name == "provider":
            if raw not in PROVIDERS:
                raise shape_error("provider", f"provider must be one of {', '.join(PROVIDERS)}")
            out[name] = raw
        elif name == "base_url":
            out[name] = _check_base_url(raw)
        elif name == "model":
            out[name] = _check_model(raw)
        elif name == "builtin_enabled":
            if not isinstance(raw, bool):
                raise shape_error(name, "builtin_enabled must be true or false")
            out[name] = raw
        elif name == "api_key":
            out[name] = None if raw in (None, "") else str(raw)
        else:
            low, high = _RANGES[name]
            value = _number(name, raw)
            if not low <= value <= high:
                raise shape_error(name, f"{name} must be from {low:g} to {high:g}")
            out[name] = value if name in ("temperature", "timeout_s") else int(value)
    return out


class ModelSettingsService:
    def __init__(
        self, store: PersonSettingStore, secrets: SecretStore, make_client: ClientFactory
    ) -> None:
        self._store = store
        self._secrets = secrets
        self._make_client = make_client

    def current(self) -> ModelSettings:
        raw = self._store.get(SETTINGS_KEY)
        if raw is None:
            return ModelSettings()
        values: dict[str, Any] = json.loads(raw)
        return ModelSettings(**values)

    def api_key(self) -> str | None:
        return self._secrets.get(API_KEY_NAME)

    def needs_key(self, settings: ModelSettings) -> bool:
        return settings.provider == "anthropic"

    def key_missing(self) -> bool:
        settings = self.current()
        return self.needs_key(settings) and self.api_key() is None

    def client(self) -> ModelClient:
        return self._make_client(self.current(), self.api_key())

    def view(self) -> dict[str, object]:
        settings = self.current()
        values: dict[str, object] = dict(asdict(settings))
        values["api_key"] = "set" if self.api_key() else "none"
        values["ready"] = settings.ready() and not self.key_missing()
        values["builtin_ready"] = values["ready"] and settings.builtin_enabled
        return values

    def update(self, changes: Mapping[str, object]) -> dict[str, object]:
        validated = _validate(changes)
        if "api_key" in validated:
            self._secrets.set(API_KEY_NAME, validated.pop("api_key"))
        current = asdict(self.current())
        merged = replace(ModelSettings(**current), **validated)
        self._store.set(SETTINGS_KEY, json.dumps(asdict(merged)))
        return self.view()

    async def probe(self) -> dict[str, object]:
        """A tiny prompt with one tool: the latency, whether the model called the tool, and the
        error code when the connection fails."""
        settings = self.current()
        if not settings.ready():
            raise DomainError(_not_set())
        tool = ToolSpec(
            "ping",
            "Call this tool once with ok set to true.",
            {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
                "additionalProperties": False,
            },
        )
        messages = [
            ModelMessage("system", "You test a tool call. Answer only with the tool call."),
            ModelMessage("user", "Call the ping tool with ok set to true."),
        ]
        started = time.monotonic()
        try:
            reply = await self.client().chat(messages, [tool], 64)
        except ModelError as exc:
            return {"ok": False, "error": exc.code, "message": exc.message}
        elapsed = int((time.monotonic() - started) * 1000)
        called = any(call.name == "ping" for call in reply.tool_calls)
        return {
            "ok": True,
            "latency_ms": reply.latency_ms or elapsed,
            "tool_calling": called,
            "context": None,
            "model": settings.model,
            "host": settings.host(),
        }


def _not_set() -> ErrorInfo:
    return ErrorInfo(
        code="model_not_set",
        message="No model is set.",
        hint="set the model in Settings (person only)",
        location="model",
    )
