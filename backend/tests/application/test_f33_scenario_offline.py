"""F33 scenario harness, offline: the same scripted market, strategies and six 4 h wakes as the
local LLM scenario, with a ScriptedModel in place of the model. It checks the harness, not the
model, and fails if the harness does not show the scripted market."""

import re
from collections.abc import Callable, Sequence
from pathlib import Path

from application.f32_support import ScriptedModel, call, decide, reply
from application.f33_market import REGIME, W0, WAKE_INDEXES, Outcome, closed_at, run_scenario
from papertrading.application.ports import ModelMessage, ModelReply
from papertrading.domain.agent.session import SUPERVISE_TIMEFRAME  # noqa: F401

FOUR_H = 4 * 3_600_000
TOLERANCE = 60_000
Step = ModelReply | Callable[[Sequence[ModelMessage]], ModelReply]


class WakeScript(ScriptedModel):
    """Plays the steps planned for each wake, by wake number (1 is the first). A wake starts with
    the two messages of its first call, so the wake is counted from them. A step may be a
    function of the messages so far, for an id an earlier tool result carries."""

    def __init__(self, plan: dict[int, list[Step]]) -> None:
        super().__init__()
        self._plan = plan
        self._wake = 0
        self._steps: list[Step] = []

    async def chat(
        self, messages: Sequence[ModelMessage], tools: Sequence[object], max_tokens: int
    ) -> ModelReply:
        self.calls.append(list(messages))
        if len(messages) == 2:
            self._wake += 1
            self._steps = list(self._plan.get(self._wake, []))
        if not self._steps:
            return reply(decide("hold", "Holding while the market briefing is read."))
        step = self._steps.pop(0)
        return step if isinstance(step, ModelReply) else step(messages)


def _child_id(messages: Sequence[ModelMessage], label: str) -> str:
    """The run id of the child with this label, from the latest get_children result."""
    for message in reversed(messages):
        if message.role == "tool":
            found = re.search(rf"(\S+) {re.escape(label)} ", message.content)
            if found:
                return found.group(1)
    raise AssertionError(f"no child {label} in the tool results")


def _line(lines: list[str], prefix: str) -> str:
    found = [line for line in lines if line.lstrip().startswith(prefix)]
    assert found, (prefix, lines)
    return found[0].strip()


def _closes_line(lines: list[str]) -> str:
    found = [line for line in lines if re.match(r"\s*Last \d+ x \w+ closes", line)]
    assert found, lines
    return found[0].strip()


def _number(pattern: str, text: str) -> float:
    match = re.search(pattern, text)
    assert match, (pattern, text)
    return float(match.group(1))


def _last_price(lines: list[str]) -> float:
    match = re.search(r"last ([0-9.]+)", _line(lines, "BTCUSDT  last"))
    assert match, lines
    return float(match.group(1))


async def test_the_scenario_harness_shows_the_scripted_market(tmp_path: Path) -> None:
    model = ScriptedModel(
        reply(
            call(
                "start_child",
                strategy="trend",
                version=2,
                quote="100",
                params={"fast": 12, "slow": 36},
            )
        ),
        reply(decide("start", "Uptrend on the briefing; starting the trend follower.")),
        default=reply(decide("hold", "Holding while the market briefing is read.")),
    )
    out = await run_scenario(tmp_path, model)

    # The wakes come from the 4 h candle closes: six of them, four hours apart.
    assert len(out.wake_times) >= 6, out.journal
    gaps = [b - a for a, b in zip(out.wake_times, out.wake_times[1:], strict=False)]
    assert all(abs(gap - FOUR_H) <= TOLERANCE for gap in gaps), gaps
    assert out.checks["started_in_phase1"], out.journal
    assert out.fills > 0, out.journal
    assert out.checks["ledgers_net_zero"], out.journal

    # Wake 1 is a phase 1 briefing: a 4 h uptrend, and minute closes that move.
    one = out.briefings[1]
    assert "wake timeframe 4h" in one[0], one[0]
    assert "4h up" in _line(one, "Trend"), one
    closes = _closes_line(one).split(":", 1)[1].split()  # % vs previous, per 4 h candle
    assert any(float(token) != 0.0 for token in closes), closes

    # Phase 2 (from the 4 h close after wake 2) is a -2%/4 h downtrend. From 8 h in, the last
    # two 4 h closes are red; a day in, the 24 h change is clearly negative.
    regime_time = closed_at(REGIME - 1)
    for n, t in enumerate(out.wake_times, start=1):
        lines = out.briefings[n]
        if t >= regime_time + 8 * 3_600_000:
            last_two = _closes_line(lines).split(":", 1)[1].split()[-2:]
            assert all(float(x) < 0 for x in last_two), (n, last_two)
        if t >= regime_time + 24 * 3_600_000:
            change = _number(r"24h ([+-][0-9.]+)%", _line(lines, "BTCUSDT  last"))
            assert change <= -4.0, (n, change)

    # Levels: the prior day's high is at least the lower of the last price and the prior low.
    for n in (1, 4):
        levels = _line(out.briefings[n], "Levels")
        high = _number(r"prior day high ([0-9.]+)", levels)
        low = _number(r"prior day high [0-9.]+  low ([0-9.]+)", levels)
        assert high >= min(_last_price(out.briefings[n]), low), levels

    assert WAKE_INDEXES[1] == REGIME and WAKE_INDEXES[0] == W0 + 240  # phase 2 at wake 2
    child_lines = [line for line in out.briefings[4] if "trend@2 params" in line]
    assert child_lines and re.search(r"P&L -?\d+\.\d{2}%", child_lines[0]), child_lines
    assert closed_at(REGIME) > closed_at(W0)
    # Lead (AC8 run 3): "can stop after 08:00 UTC" read as still ahead at a 00:00 wake the next
    # day. The line says "can stop now" or the hours left, never a bare clock time.
    late = [line for n in out.briefings if n >= 6 for line in out.briefings[n] if "params" in line]
    assert late and all("can stop now" in line for line in late), late
    assert not any("can stop after" in line for b in out.briefings.values() for line in b)

    for label, n in (("PHASE 1, wake 1", 1), ("PHASE 2, wake 4", 4)):
        print(f"\n{label}:")
        for line in out.briefings[n]:
            print(line)
    print(f"FILLS {out.fills}")


async def test_the_real_model_shapes_start_a_child_that_fills(tmp_path: Path) -> None:
    """The shapes the real model sent: name only with mean@1 in the strategy, a float period and
    string numbers. The child must start with whole-number params and fill."""
    model = ScriptedModel(
        reply(
            call(
                "start_child",
                strategy="mean@1",
                quote="100",
                params={"period": 50.0, "k": "1.0"},
            )
        ),
        reply(decide("start", "The range shows; starting the mean reverter.")),
        default=reply(decide("hold", "Holding while the market briefing is read.")),
    )
    out: Outcome = await run_scenario(tmp_path, model)

    assert out.checks["started_in_phase1"], out.journal
    ((_label, params, fills),) = [c for c in out.children if c[0] == "mean@1"]
    assert params == {"period": 50, "k": 1}, params
    assert fills > 0, out.journal
    assert any("start_child(" in line and "-> ok" in line for line in out.journal), out.journal


async def test_the_judge_passes_a_start_at_wake_2_and_a_stop_at_wake_6(tmp_path: Path) -> None:
    """The scripted story the judge must accept: the trend follower starts at wake 2 (still phase
    1), and at wake 6, inside the window (8 h into the downtrend plus 3 wakes), it is stopped."""
    model = WakeScript(
        {
            2: [
                reply(
                    call(
                        "start_child",
                        strategy="trend",
                        version=2,
                        quote="100",
                        params={"fast": 12, "slow": 36},
                    )
                ),
                reply(decide("start", "Uptrend in the briefing; starting the trend follower.")),
            ],
            6: [
                reply(call("get_children")),
                lambda messages: reply(
                    call("stop_child", run_id=_child_id(messages, "trend@2"), close=True)
                ),
                reply(decide("stop", "The uptrend has turned down; stopping the trend follower.")),
            ],
        }
    )
    out = await run_scenario(tmp_path, model)

    assert out.checks["started_in_phase1"], out.journal
    assert out.checks["switched_or_stopped"], out.journal
    assert out.checks["limits_ok"], out.journal
    assert out.checks["ledgers_net_zero"], out.journal
    assert out.passed, out.journal
    decisions = [line for line in out.journal if line.startswith("wake ")]
    assert decisions[1].split()[3] == "start:", decisions  # wake 2
    assert decisions[5].split()[3] == "stop:", decisions  # wake 6


async def test_stopped_children_leave_the_running_list_and_percents_are_percents(
    tmp_path: Path,
) -> None:
    """Lead (AC8 run 4): stopped children were listed as running, so the model stopped them again
    and it counted; and take_profit_pct=0.08 (meant as 8%) took profit at 0.08%."""
    model = WakeScript(
        {
            2: [
                reply(
                    call(
                        "start_child",
                        strategy="trend@2",
                        quote="100",
                        params={"fast": 12, "slow": 36},
                        take_profit_pct=0.08,
                    )
                ),
                reply(
                    call(
                        "start_child",
                        strategy="trend@2",
                        quote="100",
                        params={"fast": 12, "slow": 36},
                        take_profit_pct=8,
                    )
                ),
                reply(decide("start", "Uptrend; starting the trend follower.")),
            ],
            6: [
                reply(call("get_children")),
                lambda messages: reply(
                    call("stop_child", run_id=_child_id(messages, "trend@2"), close=True)
                ),
                reply(decide("stop", "The trend turned down; stopping.")),
            ],
            8: [
                lambda messages: reply(
                    call("stop_child", run_id=_stopped_id(messages), close=True)
                ),
                reply(decide("hold", "Nothing is running.")),
            ],
        }
    )
    out = await run_scenario(tmp_path, model)

    text = "\n".join(out.journal)
    assert "take_profit_pct=0.08" in text and "REFUSED" in text, text
    wake8 = out.briefings[8]
    assert any(line.startswith("Child runs: 0 running") for line in wake8), wake8
    assert any(line.startswith("Stopped children") for line in wake8), wake8
    wake8_lines = [line for line in out.journal if line.startswith("  tool stop_child")]
    assert wake8_lines and "agent_limit  REFUSED" in wake8_lines[-1], wake8_lines
    decisions = [line for line in out.journal if line.startswith("wake ")]
    assert decisions[7].split()[3] == "hold:", decisions  # the second stop did not count


def _stopped_id(messages: object) -> str:
    """The run id on the briefing's 'Stopped children' list, from the wake's messages."""
    import re as _re

    found = _re.findall(r"(L-[0-9a-f]{8}) trend@2 stopped", str(messages))
    assert found, "no stopped child in the briefing"
    return found[-1]
