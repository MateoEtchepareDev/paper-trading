"""AC6: one sentence to the local LLM, through MCP only, ends with a done backtest.

Run with: uv run pytest -m llm -q backend/tests/llm/test_success.py
The transcript is written to backend/tests/llm/last_run.log.
"""

import math
import re
from pathlib import Path
from typing import Any

import pytest

from llm.harness import LOG_PATH, LlmRun, run_once

pytestmark = [pytest.mark.llm, pytest.mark.network]

PROMPT = (
    "Create a momentum strategy for BTCUSDT on 1h candles over the last 90 days, "
    "backtest it and tell me how it did."
)
ATTEMPTS = 3
METRIC_KEYS = (
    "total_return_pct",
    "annual_return_pct",
    "max_drawdown_pct",
    "sharpe",
    "win_rate_pct",
)


def metric_values(run: LlmRun) -> list[float]:
    values: list[float] = []
    for data in run.done_runs.values():
        metrics: dict[str, Any] = data.get("metrics") or {}
        values.extend(float(metrics[key]) for key in METRIC_KEYS if metrics.get(key) is not None)
    return values


def quotes_a_run(answer: str, values: list[float]) -> bool:
    """True when the answer contains one of the run's numbers, rounded to 0, 1 or 2 decimals."""
    numbers = [float(text) for text in re.findall(r"-?\d+(?:\.\d+)?", answer)]
    return any(
        math.isclose(number, round(value, digits), abs_tol=1e-9)
        for number in numbers
        for value in values
        for digits in (0, 1, 2)
    )


async def test_momentum_request_end_to_end(tmp_path: Path) -> None:
    log: list[str] = []
    passed = False
    for attempt in range(1, ATTEMPTS + 1):
        run = await run_once(PROMPT, tmp_path / "data")
        values = metric_values(run)
        passed = bool(run.done_runs) and quotes_a_run(run.answer, values)
        log.append(
            f"attempt {attempt}: tool calls {run.tool_calls}, runs {run.run_ids}, "
            f"done {sorted(run.done_runs)}, answer quotes a done run: {passed}"
        )
        if passed:
            break

    assert passed, "\n".join(log) + f"\ntranscript: {LOG_PATH}"
