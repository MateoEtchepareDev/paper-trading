"""F32 AC9: the app's own built-in agent runs a session on the local model, with no outside client.

The ollama provider is configured from PT_TEST_LLM_URL and PT_TEST_LLM_MODEL through the admin
REST API. A built-in session on BTCUSDT with 200 USDT and 1 m wake-ups runs for 10 minutes on live
Binance data, then stops with close. The checks read the app's own database and its REST answers.

Run with: uv run pytest -m llm -q -s backend/tests/llm/test_agent_builtin_scenario.py
(run by the lead, one LLM test at a time).
"""

import asyncio
import sqlite3
import time
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from llm.harness import LLM_MODEL, LLM_URL, LOG_PATH, app_process, free_port, sandbox_process
from papertrading.adapters.outbound.admin_token import TOKEN_FILE

pytestmark = [pytest.mark.llm, pytest.mark.network]

RUN_SECONDS = 600
POLL_SECONDS = 30
START_USDT = Decimal("10000")
BUDGET = Decimal("200")
SKIPPED = ("skipped", "no_decision")


def _rows(db: Path, sql: str, params: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    with sqlite3.connect(db) as conn:
        return [tuple(row) for row in conn.execute(sql, params).fetchall()]


async def test_the_builtin_agent_runs_ten_minutes_and_stops_clean(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db = data_dir / "papertrading.db"
    sandbox_port = free_port()
    app_port = free_port()
    async with (
        sandbox_process(sandbox_port),
        app_process(app_port, sandbox_port, data_dir) as base,
        httpx.AsyncClient(base_url=base, timeout=60) as http,
    ):
        token = (data_dir / TOKEN_FILE).read_text(encoding="utf-8").strip()
        admin = {"authorization": f"Bearer {token}"}
        model = await http.put(
            "/api/settings/model",
            json={
                "provider": "ollama",
                "base_url": LLM_URL,
                "model": LLM_MODEL,
                "builtin_enabled": True,
            },
            headers=admin,
        )
        assert model.status_code == 200, model.text
        assert model.json()["api_key"] == "none"

        started = await http.post(
            "/api/agents",
            json={
                "symbols": ["BTCUSDT"],
                "quote": "200",
                "timeframe": "1m",
                "driver": "builtin",
            },
        )
        assert started.status_code == 200, started.text
        agent_id = started.json()["agent_id"]
        assert started.json()["driver"] == "builtin"

        deadline = time.monotonic() + RUN_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(POLL_SECONDS)
            view = await http.get(f"/api/agents/{agent_id}")
            assert view.status_code == 200, view.text

        stopped = await http.post(f"/api/agents/{agent_id}/stop", json={"close": True})
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["agent"]["status"] == "stopped"

        settings_view = (await http.get("/api/settings/model")).json()
        assert settings_view["api_key"] == "none"

        journal = _rows(
            db,
            "SELECT action, reasoning, latency_ms FROM agent_decisions WHERE agent_id = ? "
            "ORDER BY decision_id",
            (agent_id,),
        )
        LOG_PATH.write_text(
            f"F32 AC9 built-in session {agent_id}, model {LLM_MODEL}\n"
            + "".join(f"{a} | {lat} ms | {r}\n" for a, r, lat in journal),
            encoding="utf-8",
        )
        wakes = len(journal)
        decisions = [r for r in journal if str(r[0]) not in SKIPPED and str(r[1] or "").strip()]
        assert wakes >= 8, f"only {wakes} wake-ups were journaled"
        assert len(decisions) >= 6, f"only {len(decisions)} real decisions were journaled"

        wallet = f"agent:{agent_id}"
        nets: dict[str, Decimal] = {}
        for asset, free, locked in _rows(
            db, "SELECT asset, free_delta, locked_delta FROM ledger WHERE wallet = ?", (wallet,)
        ):
            nets[str(asset)] = (
                nets.get(str(asset), Decimal(0)) + Decimal(str(free)) + Decimal(str(locked))
            )
        assert all(value == 0 for value in nets.values()), f"ledger does not net to 0: {nets}"

        returned = Decimal(0)
        for (free,) in _rows(
            db,
            "SELECT free_delta FROM ledger WHERE wallet = ? AND kind = 'release' "
            "AND asset = 'USDT'",
            (wallet,),
        ):
            returned -= Decimal(str(free))
        spot = {
            str(asset): Decimal(str(free))
            for asset, free in _rows(
                db, "SELECT asset, free FROM wallet_balances WHERE wallet = 'spot'"
            )
        }
        assert spot.get("USDT") == START_USDT - BUDGET + returned, (
            f"spot USDT {spot.get('USDT')} is not start minus budget plus returned {returned}"
        )
        assert spot.get("BTC", Decimal(0)) == 0, "agent orders must not leave BTC in spot"
