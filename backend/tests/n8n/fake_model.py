"""A scripted OpenAI-compatible model for the F36 e2e run: POST .../chat/completions only, no
network beyond the test's own host. Each n8n execution is one wake, so a request with no tool
message starts a new wake. Wake 1 reads the briefing and logs a hold. Wake 2 reads the briefing,
places a small market buy and logs it. Later wakes read the briefing and log a hold.

It answers only requests with the run's key, records every tool call it asks for, and counts any
tool result that says "Session not found".
"""

import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

AGENT_ID = re.compile(r"A-[0-9a-f]{8}")
BUY_QUOTE = "25"


@dataclass
class Script:
    key: str
    wakes: int = 0
    calls: list[str] = field(default_factory=list[str])
    session_errors: int = 0
    _seen_results: set[str] = field(default_factory=set[str])
    _steps: list[tuple[str, dict[str, Any]]] = field(
        default_factory=list[tuple[str, dict[str, Any]]]
    )
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def reply(self, body: dict[str, Any]) -> dict[str, Any]:
        messages: list[dict[str, Any]] = body.get("messages", [])
        advertised = [str(t.get("function", {}).get("name")) for t in body.get("tools", [])]
        results = [m for m in messages if m.get("role") == "tool"]
        with self._lock:
            self._count_results(results)
            if not results:
                self.wakes += 1
                self._steps = self._plan(self.wakes, _agent_of(messages))
            if len(results) >= len(self._steps):
                return {"content": "Done.", "tool_calls": []}
            name, args = self._steps[len(results)]
            self.calls.append(name)
            full = _advertised_name(name, advertised)
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call_{self.wakes}_{len(results)}",
                        "type": "function",
                        "function": {"name": full, "arguments": json.dumps(args)},
                    }
                ],
            }

    def _count_results(self, results: list[dict[str, Any]]) -> None:
        for message in results:
            key = f"{message.get('tool_call_id')}"
            if key in self._seen_results:
                continue
            self._seen_results.add(key)
            if "Session not found" in str(message.get("content", "")):
                self.session_errors += 1

    def _plan(self, wake: int, agent_id: str) -> list[tuple[str, dict[str, Any]]]:
        briefing = ("get_briefing", {"agent_id": agent_id})
        if wake == 1:
            return [briefing, ("log_decision", _decision(agent_id, "hold", "0.4"))]
        if wake == 2:
            buy = (
                "place_order",
                {
                    "agent_id": agent_id,
                    "symbol": "BTCUSDT",
                    "side": "buy",
                    "type": "market",
                    "quote": BUY_QUOTE,
                },
            )
            return [briefing, buy, ("log_decision", _decision(agent_id, "buy", "0.6"))]
        return [briefing, ("log_decision", _decision(agent_id, "hold", "0.3"))]


def _advertised_name(name: str, advertised: list[str]) -> str:
    """n8n prefixes each MCP tool with its node name (Paper_trading_tools_get_briefing)."""
    for candidate in advertised:
        if candidate == name or candidate.endswith(f"_{name}"):
            return candidate
    return name


def _agent_of(messages: list[dict[str, Any]]) -> str:
    for message in messages:
        found = AGENT_ID.search(str(message.get("content", "")))
        if found is not None:
            return found.group(0)
    return ""


def _decision(agent_id: str, action: str, confidence: str) -> dict[str, Any]:
    return {
        "agent_id": agent_id,
        "action": action,
        "reasoning": f"Scripted {action} for the e2e run; the close is read from the briefing.",
        "confidence": confidence,
    }


class FakeModelServer:
    """Listens on all interfaces for the test's duration, so the n8n container can reach it on
    the Docker host. Every request must carry the run's key."""

    def __init__(self, port: int, key: str) -> None:
        self.port = port
        self.key = key
        self.script = Script(key)
        self._server = ThreadingHTTPServer(("0.0.0.0", port), _handler(self.script))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=10)


def _handler(script: Script) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if not self.path.split("?")[0].rstrip("/").endswith("/chat/completions"):
                self.send_error(404)
                return
            if self.headers.get("authorization") != f"Bearer {script.key}":
                self.send_error(401)
                return
            length = int(self.headers.get("content-length", "0"))
            body: dict[str, Any] = json.loads(self.rfile.read(length) or b"{}")
            message = script.reply(body)
            payload = json.dumps(
                {
                    "id": "fake",
                    "object": "chat.completion",
                    "created": 0,
                    "model": str(body.get("model", "fake")),
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls" if message["tool_calls"] else "stop",
                            "message": {"role": "assistant", **message},
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                }
            ).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return

    return Handler
