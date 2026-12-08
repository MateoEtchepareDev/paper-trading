"""F32 REST and the key secrecy check (AC1): the model settings are admin-only for writes and never
show the key; a full built-in session with the key set is searched in every REST and MCP output,
the captured logs and the database files."""

import asyncio
import dataclasses
import logging
from pathlib import Path

import httpx
import pytest
from adapters.f32_fake_model import FakeModelServer
from adapters.test_f15_mcp import base_tools, call, text_of
from application.f32_support import (
    SECRET,
    PersonSettings,
    ScriptedModel,
    build_builtin,
    decide,
    reply,
    start_and_tick,
)
from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.adapters.inbound.mcp.agent_tools import AgentTools, BriefingTools
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.outbound.model import make_client
from papertrading.application.briefing import BriefingService
from papertrading.application.model_settings import ModelSettings, ModelSettingsService
from papertrading.application.ports import ModelClient
from papertrading.application.wallets import WalletService
from papertrading.main import create_app

AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}
MODEL = "/api/settings/model"


def _real_factory(settings: ModelSettings, key: str | None) -> ModelClient:
    return make_client(
        settings.provider or "",
        settings.base_url or "",
        settings.model or "",
        key,
        settings.context,
        settings.temperature,
        settings.timeout_s,
    )


def test_the_model_settings_are_readable_but_only_the_admin_changes_them(tmp_path: Path) -> None:
    services = make_services(tmp_path / "rest.sqlite")
    services = dataclasses.replace(
        services,
        model_settings=ModelSettingsService(PersonSettings(), _MemSecrets(), _real_factory),
    )
    with TestClient(create_app(services), base_url=BASE_URL) as api:
        read = api.get(MODEL)
        assert read.status_code == 200
        assert read.json()["api_key"] == "none" and read.json()["builtin_ready"] is False
        assert api.put(MODEL, json={"model": "m"}).status_code == 401
        assert api.post(f"{MODEL}/test").status_code == 401
        changed = api.put(
            MODEL,
            json={"provider": "ollama", "base_url": "http://127.0.0.1:9", "model": "m"},
            headers=AUTH,
        )
        assert changed.status_code == 200
        assert changed.json()["ready"] is True
        bad = api.put(MODEL, json={"provider": "mystery"}, headers=AUTH)
        assert 400 <= bad.status_code < 500
        extra = api.put(MODEL, json={"nonsense": 1}, headers=AUTH)
        assert 400 <= extra.status_code < 500


def test_the_probe_reports_latency_and_tool_calling_through_http(tmp_path: Path) -> None:
    fake = FakeModelServer()
    fake.start()
    try:
        fake.queue(
            200,
            {
                "message": {
                    "content": "",
                    "tool_calls": [{"function": {"name": "ping", "arguments": {"ok": True}}}],
                },
                "prompt_eval_count": 12,
                "eval_count": 4,
            },
        )
        services = dataclasses.replace(
            make_services(tmp_path / "rest.sqlite"),
            model_settings=ModelSettingsService(PersonSettings(), _MemSecrets(), _real_factory),
        )
        with TestClient(create_app(services), base_url=BASE_URL) as api:
            api.put(
                MODEL,
                json={"provider": "ollama", "base_url": fake.base, "model": "m"},
                headers=AUTH,
            )
            probe = api.post(f"{MODEL}/test", headers=AUTH)
        assert probe.status_code == 200, probe.text
        body = probe.json()
        assert body["ok"] is True and body["tool_calling"] is True
        assert isinstance(body["latency_ms"], int)
        assert fake.requests[0].body["options"]["num_ctx"] == 16384
    finally:
        fake.stop()


def test_a_key_is_never_in_a_rest_or_mcp_output_a_log_or_the_database(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    db_path = tmp_path / "data" / "papertrading.db"
    fake = FakeModelServer()
    fake.start()
    fake.queue(401, {"error": {"message": f"bad key {SECRET}"}})

    async def session() -> list[str]:
        model = ScriptedModel(
            reply(decide("hold", "Flat market; holding for now.")),
            default=reply(decide("hold", "Still flat.")),
        )
        b = await build_builtin(tmp_path / "data", model, provider="anthropic", api_key=SECRET)
        try:
            agent_id = await start_and_tick(b)
            services = dataclasses.replace(
                make_services(tmp_path / "rest.sqlite"),
                agents=b.h.agents,
                runner=b.runner,
                model_settings=ModelSettingsService(b.person, b.secrets, _real_factory),
            )
            transport = httpx.ASGITransport(app=create_app(services))
            outputs: list[str] = []
            async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as http:
                for path in (
                    MODEL,
                    "/api/agents",
                    f"/api/agents/{agent_id}",
                    f"/api/agents/{agent_id}/journal",
                    f"/api/agents/{agent_id}/events",
                    "/api/settings",
                ):
                    outputs.append((await http.get(path)).text)
                outputs.append((await http.post(f"{MODEL}/test", headers=AUTH)).text)
            server = _mcp(tmp_path, b)
            for name, args in (
                ("get_agent", {"agent_id": agent_id}),
                ("get_agent", {}),
                ("get_briefing", {"agent_id": agent_id}),
            ):
                outputs.append(text_of(await call(server, name, args)))
            return outputs
        finally:
            await b.close()

    try:
        outputs = asyncio.run(session())
    finally:
        fake.stop()
    assert any("driver builtin" in t for t in outputs), "the session output is missing"
    assert any('"ok":' in t or '"ok": ' in t for t in outputs)
    for text in outputs:
        assert SECRET not in text
    for record in caplog.records:
        assert SECRET not in record.getMessage()
    assert caplog.records, "nothing was logged, so the log check proves nothing"
    for path in (db_path, db_path.with_name(db_path.name + "-wal")):
        if path.exists():
            assert SECRET.encode() not in path.read_bytes()
    assert SECRET not in caplog.text


def _mcp(tmp_path: Path, b: object) -> FastMCP:
    from application.f32_support import Builtin

    assert isinstance(b, Builtin)
    tools = base_tools(tmp_path / "mcp.sqlite")
    return build_mcp_server(
        tools,
        None,
        TradingTools(b.trading, WalletService(b.h.paper)),
        None,
        None,
        BriefingTools(
            BriefingService(b.trading, WalletService(b.h.paper), b.h.clock.__call__), b.h.agents
        ),
        AgentTools(b.h.agents, b.runner),
    )


class _MemSecrets:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str | None) -> None:
        if value:
            self.values[name] = value
        else:
            self.values.pop(name, None)
