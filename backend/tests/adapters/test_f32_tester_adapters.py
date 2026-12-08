"""F32 tester checks at the adapter and settings layer: the key under every failure (401 echoing
the header, 500, timeout, invalid JSON, a redirect to another host) in errors and in logs at DEBUG,
base_url hygiene, and the argument shapes the providers send."""

import json
import logging
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from adapters.f32_fake_model import FakeModelServer

from papertrading.adapters.outbound.model import make_client
from papertrading.adapters.outbound.model.anthropic import AnthropicClient
from papertrading.adapters.outbound.model.ollama import OllamaClient
from papertrading.adapters.outbound.model.openai_compat import OpenAICompatClient
from papertrading.application.model_settings import ModelSettings, ModelSettingsService
from papertrading.application.ports import ModelError, ModelMessage, ToolSpec
from papertrading.domain.errors import DomainError

KEY = "sk-test-SECRET-123"
DECIDE = ToolSpec(
    "decide",
    "Record the decision.",
    {"type": "object", "properties": {"action": {"type": "string"}}, "required": ["action"]},
)
TURN = [ModelMessage("system", "rules"), ModelMessage("user", "briefing")]
PROVIDERS = ("ollama", "openai_compatible", "anthropic")


def _client(provider: str, base: str, timeout: float = 5.0) -> Any:
    return make_client(provider, base, "m", KEY, 16384, 0.2, timeout)


@pytest.fixture
def fake() -> Iterator[FakeModelServer]:
    server = FakeModelServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


class _Redirector(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server: Any = self.server
        length = int(self.headers.get("content-length", "0"))
        self.rfile.read(length)
        server.seen.append(dict(self.headers.items()))
        self.send_response(302)
        self.send_header("Location", server.target)
        self.send_header("content-length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return


class _Sink(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server: Any = self.server
        length = int(self.headers.get("content-length", "0"))
        self.rfile.read(length)
        server.seen.append(dict(self.headers.items()))
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, format: str, *args: Any) -> None:
        return


def _serve(handler: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, list[Any]]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.seen = []  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.seen  # type: ignore[attr-defined]


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_401_that_echoes_the_key_never_shows_it(
    fake: FakeModelServer, provider: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake.queue(
        401, {"error": {"message": f"Authorization: Bearer {KEY} rejected, x-api-key {KEY}"}}
    )
    fake.queue(401, f"raw body with {KEY}".encode())
    client = _client(provider, fake.base)
    for _ in range(2):
        with pytest.raises(ModelError) as exc:
            await client.chat(TURN, [DECIDE], 64)
        assert exc.value.code == "model_refused"
        assert KEY not in exc.value.message
        assert KEY not in repr(exc.value)
    assert KEY not in caplog.text


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_500_that_echoes_the_key_is_model_unreachable_without_it(
    fake: FakeModelServer, provider: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake.queue(500, {"error": f"internal {KEY}"})
    with pytest.raises(ModelError) as exc:
        await _client(provider, fake.base).chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_unreachable"
    assert KEY not in exc.value.message and KEY not in caplog.text


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_timeout_is_model_timeout_and_logs_no_key(
    fake: FakeModelServer, provider: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake.queue(200, {}, delay=2.0)
    with pytest.raises(ModelError) as exc:
        await _client(provider, fake.base, timeout=0.3).chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_timeout"
    assert KEY not in exc.value.message and KEY not in caplog.text


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_invalid_json_is_model_bad_reply_and_logs_no_key(
    fake: FakeModelServer, provider: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake.queue(200, f"<html>{KEY}</html>".encode())
    with pytest.raises(ModelError) as exc:
        await _client(provider, fake.base).chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_bad_reply"
    assert KEY not in exc.value.message and KEY not in caplog.text


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_redirect_to_another_host_never_receives_the_key(
    provider: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    sink, sink_seen = _serve(_Sink)
    redirector, _ = _serve(_Redirector)
    redirector.seen = []  # type: ignore[attr-defined]
    redirector.target = f"http://127.0.0.1:{sink.server_address[1]}/elsewhere"  # type: ignore[attr-defined]
    try:
        base = f"http://127.0.0.1:{redirector.server_address[1]}"
        with pytest.raises(ModelError) as exc:
            await _client(provider, base).chat(TURN, [DECIDE], 64)
        assert exc.value.code in ("model_bad_reply", "model_refused", "model_unreachable")
        assert sink_seen == [], "the redirect target received a request"
        assert KEY not in exc.value.message and KEY not in caplog.text
    finally:
        redirector.shutdown()
        sink.shutdown()


def test_base_url_with_credentials_is_refused() -> None:
    service = _service()
    with pytest.raises(DomainError):
        service.update({"provider": "ollama", "base_url": "http://user:pass@model.test:11434"})


@pytest.mark.parametrize("url", ["ftp://model.test", "file:///etc/passwd", "javascript:alert(1)"])
def test_a_non_http_base_url_is_refused(url: str) -> None:
    with pytest.raises(DomainError):
        _service().update({"provider": "ollama", "base_url": url})


def test_the_view_and_the_journal_host_show_the_host_only() -> None:
    settings = ModelSettings(
        provider="ollama", base_url="http://user:pass@model.test:11434/v1?k=1", model="m"
    )
    assert "pass" not in settings.host() and "user" not in settings.host()
    assert settings.host() == "model.test:11434"


async def test_tool_arguments_as_a_json_string_and_as_an_object_both_parse() -> None:
    body_string = {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "decide", "arguments": '{"action": "hold"}'},
                        }
                    ],
                }
            }
        ]
    }
    fake = FakeModelServer()
    fake.start()
    try:
        fake.queue(200, body_string)
        fake.queue(
            200,
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "decide", "arguments": {"action": "hold"}}}
                    ],
                },
                "prompt_eval_count": 1,
                "eval_count": 1,
            },
        )
        as_string = await OpenAICompatClient(fake.base, "m", KEY, 0.2, 5.0).chat(TURN, [DECIDE], 8)
        as_dict = await OllamaClient(fake.base, "m", 16384, 0.2, 5.0).chat(TURN, [DECIDE], 8)
        assert as_string.tool_calls[0].arguments == {"action": "hold"}
        assert as_dict.tool_calls[0].arguments == {"action": "hold"}
    finally:
        fake.stop()


async def test_the_key_is_sent_only_as_a_header_and_never_in_the_body(
    fake: FakeModelServer,
) -> None:
    fake.queue(200, {"content": [{"type": "text", "text": "ok"}], "usage": {}})
    await AnthropicClient(fake.base, "m", KEY, 0.2, 5.0).chat(TURN, [DECIDE], 8)
    recorded = fake.requests[0]
    assert recorded.headers.get("x-api-key") == KEY
    assert KEY not in json.dumps(recorded.body)


def _service() -> ModelSettingsService:
    class Store:
        def __init__(self) -> None:
            self.values: dict[str, str] = {}

        def get(self, key: str) -> str | None:
            return self.values.get(key)

        def set(self, key: str, value: str) -> None:
            self.values[key] = value

    class Secrets:
        def get(self, name: str) -> str | None:
            return None

        def set(self, name: str, value: str | None) -> None:
            return None

    return ModelSettingsService(Store(), Secrets(), lambda s, k: None)  # type: ignore[arg-type,return-value]
