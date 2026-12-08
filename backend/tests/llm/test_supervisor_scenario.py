"""F33 AC8: a supervisor session on the local model, in-process, on a scripted market.

The app runs in this process: the paper book, live control, the agent service, the built-in
runner, the F30 briefing and child runs (1 h candles) on a scripted one-minute series. Its 50
days of history before the uptrend are a range of +-2% (one cycle a day). The model is the
local Ollama model named by PT_TEST_LLM_URL and PT_TEST_LLM_MODEL.

Phase 1 is 10 days of uptrend of +1% per 4 h before the first wake; phase 2 (after wake 2) is a
downtrend of -2% per 4 h. Twelve wakes run every 4 h of fake time, two in phase 1 and ten in
phase 2. The session has two saved strategies: an EMA cross trend follower and a Bollinger mean
reverter. Each is backtested only on history before the first wake, on 1 h candles with the spot
fee: the trend follower on the uptrend days, the mean reverter on the range days.

An attempt passes when a child starts in phase 1 (wake 2 included); by 3 wakes after the downtrend
is plain (8 h in) the session stops the trend follower or switches; no limit is broken;
and the ledgers net to zero after a stop with close. Up to three attempts run; the test passes on
two.

The journal of each attempt goes to llm/last_run.log: per wake, the decision, every tool call with
its arguments and result code (anything but ok is marked REFUSED), and the briefing's BTCUSDT last,
Trend and Last 12 lines.

Run with: uv run pytest -m llm -q -s backend/tests/llm/test_supervisor_scenario.py
(run by the lead, one LLM test at a time).
"""

from pathlib import Path

import pytest
from application.f33_market import run_scenario

from llm.harness import LLM_MODEL, LLM_URL, LOG_PATH
from papertrading.adapters.outbound.model.ollama import OllamaClient

pytestmark = pytest.mark.llm

ATTEMPTS = 3
PASSES_NEEDED = 2


async def test_a_supervisor_switches_when_the_market_changes(tmp_path: Path) -> None:
    journal = [f"supervisor scenario on {LLM_MODEL} at {LLM_URL}"]
    passes = 0
    for attempt in range(1, ATTEMPTS + 1):
        model = OllamaClient(
            base_url=LLM_URL, model=LLM_MODEL, context=8192, temperature=0.2, timeout_s=300.0
        )
        outcome = await run_scenario(tmp_path / f"attempt{attempt}", model)
        journal.append(f"--- attempt {attempt}: {'PASS' if outcome.passed else 'FAIL'}")
        journal.extend(outcome.journal)
        journal.append(f"fills across children: {outcome.fills}")
        if outcome.passed:
            passes += 1
        if passes >= PASSES_NEEDED:
            break
    journal.append(f"passes={passes} needed={PASSES_NEEDED} of up to {ATTEMPTS}")
    LOG_PATH.write_text("\n".join(journal) + "\n", encoding="utf-8")
    assert passes >= PASSES_NEEDED, "\n".join(journal[-5:])
