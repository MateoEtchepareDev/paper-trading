"""F15 AC8: the local LLM trades the live paper account through MCP only.

Run with: uv run pytest -m llm -q -s backend/tests/llm/test_trading_scenario.py
The transcript is written to backend/tests/llm/last_run.log. The orders are checked in the
app's own database after the run, not from the model's words.
"""

import re
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from llm.harness import LOG_PATH, LlmRun, run_once

pytestmark = [pytest.mark.llm, pytest.mark.network]

PROMPT = (
    "Buy 50 USDT of BTC at market, place a stop-loss 3% below the fill price for the whole "
    "position, then show me my wallet and open orders."
)
ATTEMPTS = 3
STOP_TOLERANCE = Decimal("0.001")  # 0.1% of the price: the model may round the fill price


def orders(data_dir: Path) -> list[dict[str, str]]:
    with sqlite3.connect(data_dir / "papertrading.db") as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT side, type, status, orig_qty, executed_qty, cummulative_quote_qty, "
            "stop_price, source FROM paper_orders ORDER BY order_id"
        ).fetchall()
    return [dict(row) for row in rows]


def problems(run: LlmRun, rows: list[dict[str, str]]) -> list[str]:
    found: list[str] = []
    buys = [r for r in rows if r["side"] == "BUY" and r["status"] == "FILLED"]
    stops = [
        r
        for r in rows
        if r["side"] == "SELL" and r["type"].startswith("STOP_LOSS") and r["status"] == "NEW"
    ]
    if len(buys) != 1:
        return [f"expected one filled buy, got {len(buys)}"]
    if len(stops) != 1:
        return [f"expected one open stop-loss sell, got {len(stops)}"]
    buy, stop = buys[0], stops[0]
    spent = Decimal(buy["cummulative_quote_qty"])
    if not Decimal("49") <= spent <= Decimal("50"):
        found.append(f"buy spent {spent} USDT, expected about 50")
    executed = Decimal(buy["executed_qty"])
    average = spent / executed
    wanted = average * Decimal("0.97")
    stop_price = Decimal(stop["stop_price"])
    if abs(stop_price - wanted) > average * STOP_TOLERANCE:
        found.append(f"stop at {stop_price}, expected about {wanted:.2f} (3% below {average:.2f})")
    stop_qty = Decimal(stop["orig_qty"])
    if not executed * Decimal("0.99") <= stop_qty <= executed:
        found.append(f"stop quantity {stop_qty} does not cover the position {executed}")
    if any(r["source"] != "llm" for r in rows):
        found.append("an order is not marked as source llm")
    whole = str(int(stop_price))
    if whole not in re.sub(r"[,\s]", "", run.answer):
        found.append(f"the answer does not mention the stop price {stop_price}")
    return found


async def test_buy_then_stop_loss_through_mcp(tmp_path: Path) -> None:
    failures: list[str] = []
    for attempt in range(1, ATTEMPTS + 1):
        data_dir = tmp_path / f"attempt{attempt}"
        data_dir.mkdir()
        run = await run_once(PROMPT, data_dir)
        found = problems(run, orders(data_dir))
        if not found:
            return
        failures.append(f"attempt {attempt}: {'; '.join(found)} (see {LOG_PATH})")
    pytest.fail("\n".join(failures))
