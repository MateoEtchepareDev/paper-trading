"""F33 at the built-in runner, with a ScriptedModel: a supervisor's wake-up runs the supervise_v1
prompt and its own tool set; start_child is journaled with its link; a refusal goes back to the
model with its hint (AC5, AC7)."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from application.f32_support import (
    ScriptedModel,
    build_builtin,
    call,
    decide,
    reply,
    start_and_tick,
)
from application.f33_support import (
    SUPERVISE_PROMPT,
    TREND,
    Supervised,
    build_supervised,
    supervise_request,
    trend_allowed,
)
from papertrading.domain.agent.builtin import AGENT_TOOLS, SUPERVISE_TOOL_NAMES, SUPERVISE_TOOLS

D = Decimal

# Values a model might send in the wrong shape: text for numbers, fractions for whole numbers,
# nulls, lists, objects, booleans and empty text. Each batch is one wake's calls to a tool.
ODD_BATCHES: tuple[tuple[object, ...], ...] = (
    ("abc", 1.5, None, [1, 2]),
    ("mean@1", True, "", 50.0),
    ({"a": 1}, "50.0", -1, "1e3"),
)
SUPERVISE_CALLS = [name for name, _, _ in SUPERVISE_TOOLS if name != "decide"]
TRADE_CALLS = [name for name, _, _ in AGENT_TOOLS if name != "decide"]


def tool_texts(messages: list[Any]) -> list[str]:
    return [getattr(m, "content", "") for m in messages if getattr(m, "role", "") == "tool"]


async def start_supervisor(s: Supervised, quote: str = "300") -> str:
    view = await s.agents.start(
        supervise_request(quote=quote, driver="builtin", allowed=[trend_allowed()])
    )
    await s.tick(600)
    assert s.runner is not None
    await s.runner.settle()
    return view.record.config.agent_id


async def test_a_wake_uses_the_supervise_prompt_and_its_tool_set(tmp_path: Path) -> None:
    model = ScriptedModel(reply(decide("hold", "Trend is intact; no change.")))
    s = await build_supervised(tmp_path, model=model)
    s.registry.add(TREND, 2, "R-trend")
    try:
        await start_supervisor(s)
        system = model.calls[0][0]
        assert system.role == "system" and system.content == SUPERVISE_PROMPT
        assert set(model.tools_seen[0]) == set(SUPERVISE_TOOL_NAMES)
        assert "place_order" not in model.tools_seen[0]
    finally:
        await s.close()


async def test_start_child_is_journaled_with_its_link(tmp_path: Path) -> None:
    model = ScriptedModel(
        reply(call("start_child", strategy=TREND, version=2, quote="100", params={"fast": 10})),
        default=reply(decide("hold", "Child started; holding the rest.")),
    )
    s = await build_supervised(tmp_path, model=model)
    s.registry.add(TREND, 2, "R-trend")
    try:
        agent = await start_supervisor(s)
        children = await s.live.children(agent)
        assert len(children) == 1
        run_id = children[0].record.config.run_id
        assert s.spot("USDT") == D("700")
        rows = s.store.decisions(agent, 5, 0)
        assert any(run_id in row.children for row in rows)
    finally:
        await s.close()


async def test_a_refused_start_goes_back_to_the_model_with_its_hint(tmp_path: Path) -> None:
    model = ScriptedModel(
        reply(call("start_child", strategy=TREND, version=2, quote="100", params={"fast": 99})),
        default=reply(decide("hold", "Refused; no child started.")),
    )
    s = await build_supervised(tmp_path, model=model)
    s.registry.add(TREND, 2, "R-trend")
    try:
        agent = await start_supervisor(s)
        assert len(model.calls) >= 2
        texts = tool_texts(model.calls[1])
        assert any("limit params" in t and "Hint:" in t for t in texts)
        assert await s.live.children(agent) == []
        assert s.spot("USDT") == D("700")
    finally:
        await s.close()


def odd_calls(tools: Any, name: str, batch: tuple[object, ...]) -> list[Any]:
    """The tool called once per value, every argument set to that value, then once with none."""
    schema = next(s for n, _, s in tools if n == name)
    keys = list(schema.get("properties", {}))
    calls = [call(name, **{key: value for key in keys}) for value in batch]
    return [*calls, call(name)]


def assert_journaled_without_internal(rows: list[Any], expected_calls: int) -> None:
    """The wake ended as a decision with every tool call journaled: no wake ends as internal."""
    assert all(not row.reasoning.startswith("internal") for row in rows), [
        r.reasoning for r in rows
    ]
    holds = [row for row in rows if row.action == "hold"]
    assert holds, [(r.action, r.reasoning) for r in rows]
    notes = json.loads(holds[0].tool_calls or "[]")
    assert len(notes) == expected_calls, notes


@pytest.mark.parametrize("name", SUPERVISE_CALLS)
@pytest.mark.parametrize("batch", ODD_BATCHES)
async def test_odd_argument_types_never_end_a_supervisor_wake(
    tmp_path: Path, name: str, batch: tuple[object, ...]
) -> None:
    calls = odd_calls(SUPERVISE_TOOLS, name, batch)
    model = ScriptedModel(
        reply(*calls, decide("hold", "Odd arguments are refused; holding.")),
        default=reply(decide("hold", "Holding.")),
    )
    s = await build_supervised(tmp_path, model=model)
    s.registry.add(TREND, 2, "R-trend")
    try:
        agent = await start_supervisor(s)
        assert_journaled_without_internal(s.store.decisions(agent, 20, 0), len(calls) + 1)
    finally:
        await s.close()


@pytest.mark.parametrize("name", TRADE_CALLS)
@pytest.mark.parametrize("batch", ODD_BATCHES)
async def test_odd_argument_types_never_end_a_trade_wake(
    tmp_path: Path, name: str, batch: tuple[object, ...]
) -> None:
    calls = odd_calls(AGENT_TOOLS, name, batch)
    model = ScriptedModel(
        reply(*calls, decide("hold", "Odd arguments are refused; holding.")),
        default=reply(decide("hold", "Holding.")),
    )
    b = await build_builtin(tmp_path, model)
    try:
        agent_id = await start_and_tick(b)
        assert_journaled_without_internal(b.h.store.decisions(agent_id, 20, 0), len(calls) + 1)
    finally:
        await b.close()


async def test_a_decision_to_start_after_a_failed_start_says_why(tmp_path: Path) -> None:
    model = ScriptedModel(
        reply(call("decide", action="stop", reasoning="Stopping a child.", confidence="0.5")),
        reply(call("start_child", strategy=TREND, version=2, quote="100", params={"fast": 99})),
        reply(decide("start", "Starting the trend follower.")),
        default=reply(decide("hold", "No child started; holding.")),
    )
    s = await build_supervised(tmp_path, model=model)
    s.registry.add(TREND, 2, "R-trend")
    try:
        agent = await start_supervisor(s)
        assert "no_child_stopped" in tool_texts(model.calls[1])[-1]
        assert "stop_child" in tool_texts(model.calls[1])[-1]
        texts = tool_texts(model.calls[3])
        assert any(
            "no_child_started" in t and "start_child failed: agent_limit" in t for t in texts
        )
        assert await s.live.children(agent) == []
    finally:
        await s.close()


async def test_start_child_takes_name_at_version_and_whole_numbers(tmp_path: Path) -> None:
    model = ScriptedModel(
        reply(call("start_child", strategy=f"{TREND}@2", version=3, quote="100")),
        reply(call("start_child", strategy=TREND, version=2.5, quote="100")),
        reply(
            call(
                "start_child",
                strategy=f"{TREND}@2",
                version=2.0,
                quote="100",
                params={"fast": "12.0"},
            )
        ),
        reply(decide("start", "Started the trend follower.")),
    )
    s = await build_supervised(tmp_path, model=model)
    s.registry.add(TREND, 2, "R-trend")
    try:
        agent = await start_supervisor(s)
        assert "but version is 3" in tool_texts(model.calls[1])[-1]
        assert "must be a whole number" in tool_texts(model.calls[2])[-1]
        children = await s.live.children(agent)
        assert len(children) == 1, tool_texts(model.calls[3])
        assert dict(children[0].record.config.params) == {"fast": 12}
    finally:
        await s.close()
