"""F31 AC10: the local LLM runs an agent session through MCP only.

Run with: uv run pytest -m llm -q -s backend/tests/llm/test_agent_external_scenario.py
The run is checked in the app's own database after the chat. The app (and so the session) stops
when the harness ends, and the data folder is temporary.
"""

import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from llm.harness import LOG_PATH, LlmRun, run_once

pytestmark = [pytest.mark.llm, pytest.mark.network]

PROMPT = (
    "Start an agent session on BTCUSDT with 200 USDT and a 3% daily loss limit, read its "
    "briefing, decide whether to buy, hold or place a limit order, do it, and log your decision "
    "with your reasoning."
)
ATTEMPTS = 3


def sessions(data_dir: Path) -> list[tuple[str, str, dict[str, Any]]]:
    with sqlite3.connect(data_dir / "papertrading.db") as db:
        rows = db.execute("SELECT agent_id, status, config FROM agent_sessions").fetchall()
        return [(agent_id, status, json.loads(config)) for agent_id, status, config in rows]


def decisions(data_dir: Path, agent_id: str) -> list[tuple[str, str]]:
    with sqlite3.connect(data_dir / "papertrading.db") as db:
        rows = db.execute(
            "SELECT action, reasoning FROM agent_decisions WHERE agent_id = ?", (agent_id,)
        ).fetchall()
    return [(action, reasoning) for action, reasoning in rows]


def spot_balances(data_dir: Path) -> dict[str, Decimal]:
    with sqlite3.connect(data_dir / "papertrading.db") as db:
        rows = db.execute(
            "SELECT asset, free FROM wallet_balances WHERE wallet = 'spot'"
        ).fetchall()
    return {asset: Decimal(str(free)) for asset, free in rows}


def problems(run: LlmRun, data_dir: Path) -> list[str]:
    rows = sessions(data_dir)
    running = [r for r in rows if r[1] == "running"]
    if len(running) != 1:
        return [f"expected one running session, got {[(r[0], r[1]) for r in rows]}"]
    agent_id, _, config = running[0]
    found: list[str] = []
    if Decimal(config["budget"]) != Decimal("200"):
        found.append(f"reserved {config['budget']} USDT, expected 200")
    loss = config["limits"]["daily_loss_pct"]
    if Decimal(str(loss)) != Decimal("3"):
        found.append(f"daily loss is {loss}, expected 3%")
    logged = [d for d in decisions(data_dir, agent_id) if d[1].strip()]
    if not logged:
        found.append("no log_decision with reasoning")
    if agent_id not in run.answer:
        found.append(f"the answer does not name the session {agent_id}")
    # The app starts with 10000 USDT; the session takes 200 of it and nothing else leaves spot.
    spot = spot_balances(data_dir)
    if spot.get("USDT") != Decimal("9800"):
        found.append(f"spot USDT is {spot.get('USDT')}, expected 9800 after the reservation")
    if spot.get("BTC", Decimal("0")) != Decimal("0"):
        found.append(f"spot BTC is {spot.get('BTC')}; agent orders must not touch spot")
    return found


async def test_start_an_agent_session_read_it_decide_and_journal(tmp_path: Path) -> None:
    failures: list[str] = []
    for attempt in range(1, ATTEMPTS + 1):
        data_dir = tmp_path / f"attempt{attempt}"
        data_dir.mkdir()
        run = await run_once(PROMPT, data_dir)
        found = problems(run, data_dir)
        if not found:
            return
        failures.append(f"attempt {attempt}: {'; '.join(found)} (see {LOG_PATH})")
    pytest.fail("\n".join(failures))
