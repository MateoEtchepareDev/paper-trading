"""A scripted OpenAI-compatible model for the F35 e2e run: POST /v1/chat/completions only, no
network. Wake 1 calls get_briefing, then decide (hold). Wake 2 calls get_briefing, place_order (a
small market buy) and decide (buy). Later wakes hold. The connection probe (a `ping` tool) is
answered with the tool call. Started and stopped by playwright.config.ts."""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BUY_QUOTE = "25"
SCRIPT = {
    1: [
        ("get_briefing", {}),
        (
            "decide",
            {
                "action": "hold",
                "reasoning": (
                    "Trend is flat; waiting for the next close. "
                    "<img src=x onerror=alert(1)> **bold**"
                ),
                "confidence": "0.4",
            },
        ),
    ],
    2: [
        ("get_briefing", {}),
        ("place_order", {"symbol": "BTCUSDT", "side": "buy", "type": "market", "quote": BUY_QUOTE}),
        (
            "decide",
            {
                "action": "buy",
                "reasoning": "Small test buy on a rising close.",
                "confidence": "0.6",
            },
        ),
    ],
}
HOLD_FOREVER = [
    ("get_briefing", {}),
    ("decide", {"action": "hold", "reasoning": "No change worth acting on.", "confidence": "0.3"}),
]
wakes = 0


def reply_for(body: dict) -> dict:
    global wakes
    messages = body.get("messages", [])
    tools = [t.get("function", {}).get("name") for t in body.get("tools", [])]
    if "ping" in tools:
        call = {"name": "ping", "arguments": {"ok": True}}
    else:
        if len(messages) == 2:
            wakes += 1
        steps = SCRIPT.get(wakes, HOLD_FOREVER)
        done = sum(1 for m in messages if m.get("role") == "tool")
        if done >= len(steps):
            return {"content": "Done.", "tool_calls": []}
        name, args = steps[done]
        call = {"name": name, "arguments": args}
    return {
        "content": "",
        "tool_calls": [
            {
                "id": f"call_{wakes}_{len(messages)}",
                "type": "function",
                "function": {"name": call["name"], "arguments": json.dumps(call["arguments"])},
            }
        ],
    }


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        if not self.path.rstrip("/").endswith("/v1/chat/completions"):
            self.send_error(404)
            return
        length = int(self.headers.get("content-length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        message = reply_for(body)
        payload = json.dumps(
            {
                "id": "fake",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {"role": "assistant", **message},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            }
        ).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


if __name__ == "__main__":
    port = int(sys.argv[1])
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
