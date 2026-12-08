"""F32 model adapters against a local fake server with the real APIs' request and reply shapes
(AC2): Ollama num_ctx, the tool-call round trip of all three, thinking stripped, and the four error
codes with no key in any error text."""

import socket
from collections.abc import Iterator

import pytest
from adapters.f32_fake_model import FakeModelServer

from papertrading.adapters.outbound.model import make_client
from papertrading.adapters.outbound.model.anthropic import AnthropicClient, messages_url
from papertrading.adapters.outbound.model.messages import strip_thinking
from papertrading.adapters.outbound.model.ollama import OllamaClient
from papertrading.adapters.outbound.model.openai_compat import OpenAICompatClient, completions_url
from papertrading.application.ports import ModelError, ModelMessage, ToolCall, ToolSpec

KEY = "sk-test-SECRET-123"
DECIDE = ToolSpec(
    "decide",
    "Record the decision.",
    {"type": "object", "properties": {"action": {"type": "string"}}, "required": ["action"]},
)
TURN = [
    ModelMessage("system", "rules"),
    ModelMessage("user", "briefing"),
    ModelMessage(
        "assistant",
        "Checking.",
        tool_calls=(ToolCall("c1", "get_orders", {"status": "open"}),),
    ),
    ModelMessage("tool", "no open orders", tool_call_id="c1", tool_name="get_orders"),
]


@pytest.fixture
def fake() -> Iterator[FakeModelServer]:
    server = FakeModelServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


async def test_ollama_sends_num_ctx_and_round_trips_tool_calls(fake: FakeModelServer) -> None:
    fake.queue(
        200,
        {
            "message": {
                "role": "assistant",
                "content": "<think>plan the wake</think>Checking the book.",
                "tool_calls": [
                    {"function": {"name": "get_orders", "arguments": {"status": "open"}}}
                ],
            },
            "prompt_eval_count": 321,
            "eval_count": 45,
        },
    )
    client = OllamaClient(fake.base, "qwen-test", 16384, 0.2, 5.0)
    reply = await client.chat(TURN, [DECIDE], 512)
    sent = fake.requests[0]
    assert sent.path == "/api/chat"
    assert sent.body["options"]["num_ctx"] == 16384
    assert sent.body["model"] == "qwen-test" and sent.body["stream"] is False
    assert sent.body["tools"][0]["function"]["name"] == "decide"
    assert sent.body["messages"][3] == {
        "role": "tool",
        "content": "no open orders",
        "tool_name": "get_orders",
    }
    assert sent.body["messages"][2]["tool_calls"][0]["function"]["arguments"] == {"status": "open"}
    assert reply.text == "Checking the book."
    assert reply.tool_calls == (ToolCall("ollama_0", "get_orders", {"status": "open"}),)
    assert (reply.tokens_in, reply.tokens_out) == (321, 45)
    assert reply.latency_ms >= 0


async def test_openai_compatible_round_trips_string_arguments(fake: FakeModelServer) -> None:
    fake.queue(
        200,
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "<think>hmm</think>Placing it.",
                        "tool_calls": [
                            {
                                "id": "call_9",
                                "type": "function",
                                "function": {
                                    "name": "place_order",
                                    "arguments": '{"symbol": "BTCUSDT", "side": "buy"}',
                                },
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 200, "completion_tokens": 30},
        },
    )
    client = OpenAICompatClient(f"{fake.base}/v1", "lm-test", KEY, 0.2, 5.0)
    reply = await client.chat(TURN, [DECIDE], 512)
    sent = fake.requests[0]
    assert sent.path == "/v1/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.body["max_tokens"] == 512 and sent.body["temperature"] == 0.2
    assistant = sent.body["messages"][2]
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"status": "open"}'
    assert sent.body["messages"][3] == {
        "role": "tool",
        "tool_call_id": "c1",
        "content": "no open orders",
    }
    assert reply.text == "Placing it."
    assert reply.tool_calls == (
        ToolCall("call_9", "place_order", {"symbol": "BTCUSDT", "side": "buy"}),
    )
    assert (reply.tokens_in, reply.tokens_out) == (200, 30)


async def test_anthropic_round_trips_tool_use_and_tool_result(fake: FakeModelServer) -> None:
    fake.queue(
        200,
        {
            "content": [
                {"type": "text", "text": "Deciding. <think>no</think>"},
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "decide",
                    "input": {"action": "hold"},
                },
            ],
            "usage": {"input_tokens": 150, "output_tokens": 25},
        },
    )
    client = AnthropicClient(fake.base, "claude-test", KEY, 0.2, 5.0)
    reply = await client.chat(TURN, [DECIDE], 512)
    sent = fake.requests[0]
    assert sent.path == "/v1/messages"
    assert sent.headers["x-api-key"] == KEY
    assert sent.headers["anthropic-version"] == "2023-06-01"
    assert sent.body["system"] == "rules"
    assert sent.body["tools"][0]["input_schema"]["required"] == ["action"]
    roles = [m["role"] for m in sent.body["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert sent.body["messages"][1]["content"][1] == {
        "type": "tool_use",
        "id": "c1",
        "name": "get_orders",
        "input": {"status": "open"},
    }
    assert sent.body["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "c1", "content": "no open orders"}
    ]
    assert reply.text == "Deciding."
    assert reply.tool_calls == (ToolCall("toolu_1", "decide", {"action": "hold"}),)
    assert (reply.tokens_in, reply.tokens_out) == (150, 25)


def test_url_shapes_accept_a_base_with_or_without_v1() -> None:
    assert completions_url("http://h:1") == "http://h:1/v1/chat/completions"
    assert completions_url("http://h:1/v1/") == "http://h:1/v1/chat/completions"
    assert messages_url("http://h:1") == "http://h:1/v1/messages"
    assert messages_url("http://h:1/v1") == "http://h:1/v1/messages"


def test_thinking_text_is_removed_including_an_unclosed_block() -> None:
    assert strip_thinking("<think>a</think>Hello <think>b</think>world") == "Hello world"
    assert strip_thinking("Answer <think>never closed") == "Answer"


def test_make_client_picks_the_adapter_per_provider() -> None:
    assert isinstance(make_client("ollama", "http://h", "m", None, 16384, 0.2, 5), OllamaClient)
    assert isinstance(
        make_client("openai_compatible", "http://h", "m", None, 16384, 0.2, 5), OpenAICompatClient
    )
    assert isinstance(
        make_client("anthropic", "http://h", "m", KEY, 16384, 0.2, 5), AnthropicClient
    )
    with pytest.raises(ValueError):
        make_client("mystery", "http://h", "m", None, 16384, 0.2, 5)


async def test_a_refused_request_gives_model_refused_without_the_key(
    fake: FakeModelServer,
) -> None:
    fake.queue(401, {"error": {"message": f"invalid key {KEY} for this account"}})
    client = OpenAICompatClient(fake.base, "m", KEY, 0.2, 5.0)
    with pytest.raises(ModelError) as exc:
        await client.chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_refused"
    assert "HTTP 401" in exc.value.message
    assert KEY not in exc.value.message and "***" in exc.value.message


async def test_a_server_error_gives_model_unreachable(fake: FakeModelServer) -> None:
    fake.queue(503, {"error": "busy"})
    client = OllamaClient(fake.base, "m", 16384, 0.2, 5.0)
    with pytest.raises(ModelError) as exc:
        await client.chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_unreachable"


async def test_a_closed_port_gives_model_unreachable_without_the_url_path() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    client = AnthropicClient(f"http://127.0.0.1:{port}", "m", KEY, 0.2, 2.0)
    with pytest.raises(ModelError) as exc:
        await client.chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_unreachable"
    assert KEY not in exc.value.message


async def test_a_slow_reply_gives_model_timeout(fake: FakeModelServer) -> None:
    fake.queue(200, {"message": {"content": "late"}}, delay=1.0)
    client = OllamaClient(fake.base, "m", 16384, 0.2, 0.2)
    with pytest.raises(ModelError) as exc:
        await client.chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_timeout"


async def test_a_reply_that_is_not_a_model_reply_gives_model_bad_reply(
    fake: FakeModelServer,
) -> None:
    fake.queue(200, b"<html>not json</html>")
    client = OpenAICompatClient(fake.base, "m", None, 0.2, 5.0)
    with pytest.raises(ModelError) as exc:
        await client.chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_bad_reply"


async def test_a_tool_call_without_a_name_gives_model_bad_reply(fake: FakeModelServer) -> None:
    fake.queue(200, {"message": {"content": "", "tool_calls": [{"function": {"arguments": {}}}]}})
    client = OllamaClient(fake.base, "m", 16384, 0.2, 5.0)
    with pytest.raises(ModelError) as exc:
        await client.chat(TURN, [DECIDE], 64)
    assert exc.value.code == "model_bad_reply"
