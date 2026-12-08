"""Runs the local LLM against the app through MCP only. Used by the llm-marked tests.

Starts a host sandbox (python -m pt_sandbox) and the app (uvicorn) on free ports, connects with
the MCP Streamable HTTP client, turns the MCP tools into Ollama tools, and loops on Ollama's
/api/chat until the model answers without a tool call or MAX_TOOL_CALLS is reached.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import CallToolResult, Tool

from llm.process_job import kill_children_with_this_process

MAX_TOOL_CALLS = 25
NUM_CTX = 16384
LOG_PATH = Path(__file__).with_name("last_run.log")
RUN_ID = re.compile(r"\br-[0-9a-f]{8}\b")
# The team's local model (test configuration only; the app has no model address of its own).
LLM_URL = os.environ.get("PT_TEST_LLM_URL", "http://10.1.1.52:11434")
LLM_MODEL = os.environ.get("PT_TEST_LLM_MODEL", "qwen3.5:27b")


@dataclass
class LlmRun:
    answer: str
    run_ids: list[str]
    tool_calls: int
    transcript: list[str] = field(default_factory=list[str])
    done_runs: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@asynccontextmanager
async def sandbox_process(port: int) -> AsyncIterator[None]:
    kill_children_with_this_process()
    process = subprocess.Popen(
        [sys.executable, "-m", "pt_sandbox", "--listen", f"tcp:127.0.0.1:{port}"]
    )
    try:
        await _wait_for_port(port, process)
        yield
    finally:
        process.terminate()
        process.wait(timeout=30)


async def _wait_for_port(port: int, process: subprocess.Popen[bytes]) -> None:
    for _ in range(300):
        if process.poll() is not None:
            raise RuntimeError(f"sandbox exited with {process.returncode}")
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.1)
            continue
        writer.close()
        return
    raise RuntimeError("sandbox did not start listening")


@asynccontextmanager
async def app_process(port: int, sandbox_port: int, data_dir: Path) -> AsyncIterator[str]:
    env = dict(os.environ)
    env.update(
        {
            "PT_HOST": "127.0.0.1",
            "PT_PORT": str(port),
            "PT_SANDBOX_ADDRESS": f"tcp:127.0.0.1:{sandbox_port}",
            "PT_DATA_DIR": str(data_dir),
        }
    )
    # conftest clears PT_* for isolation, so the LLM test takes its holdout from its own variable.
    holdout = os.environ.get("LLM_TEST_HOLDOUT_PCT")
    if holdout:
        env["PT_HOLDOUT_PCT"] = holdout
    kill_children_with_this_process()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "papertrading.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        await _wait_for_health(base, process)
        yield base
    finally:
        process.terminate()
        process.wait(timeout=30)


async def _wait_for_health(base: str, process: subprocess.Popen[bytes]) -> None:
    async with httpx.AsyncClient() as http:
        for _ in range(300):
            if process.poll() is not None:
                raise RuntimeError(f"app exited with {process.returncode}")
            try:
                if (await http.get(f"{base}/health")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
    raise RuntimeError("app did not become healthy")


def ollama_tools(tools: list[Tool]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": tool.inputSchema,
            },
        }
        for tool in tools
    ]


def result_text(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


def _arguments(raw: object) -> dict[str, Any]:
    if isinstance(raw, str):
        return dict(json.loads(raw or "{}"))
    return dict(raw) if isinstance(raw, dict) else {}


async def _chat(
    http: httpx.AsyncClient, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> dict[str, Any]:
    response = await http.post(
        f"{LLM_URL}/api/chat",
        json={
            "model": LLM_MODEL,
            "messages": messages,
            "tools": tools,
            "think": False,
            "stream": False,
            "options": {"num_ctx": NUM_CTX},
        },
        timeout=900,
    )
    response.raise_for_status()
    message: dict[str, Any] = response.json()["message"]
    return message


async def _collect_done_runs(
    session: ClientSession, run_ids: list[str]
) -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    for run_id in dict.fromkeys(run_ids):
        result = await session.call_tool("get_run", {"run_id": run_id})
        data = result.structuredContent or {}
        if data.get("status") == "done":
            done[run_id] = data
    return done


async def ask(prompt: str, base: str, log_path: Path = LOG_PATH) -> LlmRun:
    """Run one chat through the app's MCP tools and return the answer and the run ids."""
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": f"You are a trading-strategy assistant with tools for backtests. "
            f"Today is {today} (UTC). Use the tools; do not invent results.",
        },
        {"role": "user", "content": prompt},
    ]
    transcript: list[str] = [f"USER: {prompt}"]
    run_ids: list[str] = []
    calls = 0
    answer = ""
    async with (
        streamablehttp_client(f"{base}/mcp/") as (read, write, _session_id),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        listed = await session.list_tools()
        tools = ollama_tools(listed.tools)
        async with httpx.AsyncClient() as http:
            while True:
                message = await _chat(http, messages, tools)
                messages.append(message)
                requested = message.get("tool_calls") or []
                if not requested:
                    answer = str(message.get("content") or "")
                    transcript.append(f"ASSISTANT: {answer}")
                    break
                if calls + len(requested) > MAX_TOOL_CALLS:
                    transcript.append(f"STOP: more than {MAX_TOOL_CALLS} tool calls")
                    break
                for call in requested:
                    calls += 1
                    function = call["function"]
                    name = str(function["name"])
                    args = _arguments(function.get("arguments"))
                    transcript.append(f"CALL {calls}: {name} {json.dumps(args)[:2000]}")
                    result = await session.call_tool(name, args)
                    text = result_text(result)
                    run_ids.extend(RUN_ID.findall(text))
                    transcript.append(
                        f"RESULT {calls}{' (error)' if result.isError else ''}:\n{text}"
                    )
                    messages.append({"role": "tool", "content": text, "tool_name": name})
        done = await _collect_done_runs(session, run_ids)
    log_path.write_text("\n\n".join(transcript) + "\n", encoding="utf-8")
    return LlmRun(
        answer=answer,
        run_ids=list(dict.fromkeys(run_ids)),
        tool_calls=calls,
        transcript=transcript,
        done_runs=done,
    )


async def run_once(prompt: str, data_dir: Path) -> LlmRun:
    """Start the sandbox and the app on free ports, ask once, then stop both."""
    sandbox_port = free_port()
    app_port = free_port()
    started = time.monotonic()
    async with (
        sandbox_process(sandbox_port),
        app_process(app_port, sandbox_port, data_dir) as base,
    ):
        run = await ask(prompt, base)
    run.transcript.append(f"elapsed {time.monotonic() - started:.0f} s")
    LOG_PATH.write_text("\n\n".join(run.transcript) + "\n", encoding="utf-8")
    return run
