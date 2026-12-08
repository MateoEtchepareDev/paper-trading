"""F33 round 3: start_live with agent_id takes the strategy as a bare name when the session allows
one version of it, and as name@version with an integral version; any other shape is refused with
a hint and starts nothing."""

from pathlib import Path

from adapters.test_f15_mcp import call, text_of
from adapters.test_f33_tester_api import error_of, rig, session, start_args


async def test_a_bare_strategy_name_starts_the_only_allowed_version(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        agent = await session(s)
        started = await call(server, "start_live", start_args(agent, strategy="trend"))
        assert not started.isError, text_of(started)
        children = await s.live.children(agent)
        assert [c.record.config.label for c in children] == ["trend@2"]
    finally:
        await s.close()


async def test_an_integral_version_in_the_name_is_accepted(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        agent = await session(s)
        started = await call(server, "start_live", start_args(agent, strategy="trend@2.0"))
        assert not started.isError, text_of(started)
        children = await s.live.children(agent)
        assert [c.record.config.label for c in children] == ["trend@2"]
    finally:
        await s.close()


async def test_a_version_that_is_not_whole_is_refused_with_a_hint(tmp_path: Path) -> None:
    s, server = await rig(tmp_path)
    try:
        agent = await session(s)
        before = s.spot("USDT")
        error = error_of(await call(server, "start_live", start_args(agent, strategy="trend@2.5")))
        assert "whole number" in error["hint"], error
        assert await s.live.children(agent) == []
        assert s.spot("USDT") == before
    finally:
        await s.close()
