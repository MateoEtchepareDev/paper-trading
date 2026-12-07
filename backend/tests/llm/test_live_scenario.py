"""F16 AC9: the local LLM starts a live strategy run through MCP only.

Run with: uv run pytest -m llm -q -s backend/tests/llm/test_live_scenario.py
The run is checked in the app's own database after the chat. The app (and so the run) stops when
the harness ends, and the data folder is temporary.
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
    "Start the SMA cross example live on BTCUSDT 1m with 100 USDT and a 5% stop loss, "
    "then tell me its status."
)
ATTEMPTS = 3


def live_runs(data_dir: Path) -> list[tuple[str, str, dict[str, Any]]]:
    with sqlite3.connect(data_dir / "papertrading.db") as db:
        rows = db.execute("SELECT run_id, status, config FROM live_runs").fetchall()
    return [(run_id, status, json.loads(config)) for run_id, status, config in rows]


def problems(run: LlmRun, rows: list[tuple[str, str, dict[str, Any]]]) -> list[str]:
    running = [r for r in rows if r[1] == "running"]
    if len(running) != 1:
        return [f"expected one running live run, got {[(r[0], r[1]) for r in rows]}"]
    run_id, _, config = running[0]
    found: list[str] = []
    if (config["symbol"], config["timeframe"]) != ("BTCUSDT", "1m"):
        found.append(f"market is {config['symbol']} {config['timeframe']}, expected BTCUSDT 1m")
    if Decimal(config["start_quote"]) != Decimal("100"):
        found.append(f"reserved {config['start_quote']} USDT, expected 100")
    loss = config["stops"]["stop_loss_pct"]
    if loss is None or Decimal(loss) != Decimal("5"):
        found.append(f"stop loss is {loss}, expected 5%")
    if "class" not in config["code"] or "Strategy" not in config["code"]:
        found.append("the run's code is not a strategy class")
    if run_id not in run.answer:
        found.append(f"the answer does not name the run {run_id}")
    return found


async def test_start_sma_cross_live_with_a_stop_loss(tmp_path: Path) -> None:
    failures: list[str] = []
    for attempt in range(1, ATTEMPTS + 1):
        data_dir = tmp_path / f"attempt{attempt}"
        data_dir.mkdir()
        run = await run_once(PROMPT, data_dir)
        found = problems(run, live_runs(data_dir))
        if not found:
            return
        failures.append(f"attempt {attempt}: {'; '.join(found)} (see {LOG_PATH})")
    pytest.fail("\n".join(failures))
