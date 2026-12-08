"""F35 qualification: the list the web offers is the test a start applies, with holdout off and on
(the same Supervisor code path, so the two cannot disagree)."""

from pathlib import Path

import pytest

from application.f31_support import SYMBOL
from application.f33_support import MEAN, TREND, build_supervised
from papertrading.application.agents import AllowRequest
from papertrading.application.supervisor import CAUSE_HOLDOUT, CAUSE_NO_BACKTEST, CAUSE_WARNINGS
from papertrading.domain.errors import DomainError


@pytest.mark.parametrize("holdout_pct", [0.0, 20.0])
async def test_qualification_matches_what_a_start_applies(
    tmp_path: Path, holdout_pct: float
) -> None:
    s = await build_supervised(tmp_path, holdout_pct=holdout_pct)
    try:
        s.registry.add(TREND, 2, "R-trend", hold="checked")
        s.registry.add(MEAN, 1, "R-mean-warned", warnings=1, hold="checked")
        s.registry.add(MEAN, 1, "R-mean-unchecked", hold="unchecked")
        rows = await s.supervisor.qualification([(TREND, 2), (MEAN, 1)], (SYMBOL,))
        by_key = {(r.name, r.version): r for r in rows}

        assert by_key[(TREND, 2)].qualified
        assert by_key[(TREND, 2)].run_id == "R-trend"
        assert by_key[(TREND, 2)].cause == "" and by_key[(TREND, 2)].reason == ""

        # Holdout off: the unchecked clean run qualifies MEAN@1; holdout on: it does not.
        mean = by_key[(MEAN, 1)]
        assert mean.qualified is (holdout_pct == 0.0)
        if mean.qualified:
            assert mean.run_id == "R-mean-unchecked"
        else:
            assert mean.cause == CAUSE_HOLDOUT
            assert mean.reason.startswith("the version needs a finished backtest")

        for name, version in ((TREND, 2), (MEAN, 1)):
            try:
                await s.supervisor.qualify([AllowRequest(name=name, version=version)], (SYMBOL,))
                started = True
            except DomainError as exc:
                assert exc.info.code == "strategy_not_qualified"
                assert exc.info.hint == by_key[(name, version)].reason
                started = False
            assert started == by_key[(name, version)].qualified
    finally:
        await s.close()


async def test_a_version_with_only_warned_runs_is_not_qualified_either_way(tmp_path: Path) -> None:
    s = await build_supervised(tmp_path)
    try:
        s.registry.add(TREND, 2, "R-warned", warnings=2)
        (row,) = await s.supervisor.qualification([(TREND, 2)], (SYMBOL,))
        assert not row.qualified
        assert row.run_id is None
        assert row.cause == CAUSE_WARNINGS
        (empty,) = await s.supervisor.qualification([(MEAN, 1)], (SYMBOL,))
        assert empty.cause == CAUSE_NO_BACKTEST
    finally:
        await s.close()


async def test_a_clean_run_with_the_holdout_off_notice_qualifies(tmp_path: Path) -> None:
    """Lead (F35): with the holdout off every real run carries the holdout_off notice. It is not a
    guard warning (the holdout has its own rule), so a clean run qualifies; a run with a guard
    warning as well still does not."""
    s = await build_supervised(tmp_path, holdout_pct=0.0)
    try:
        s.registry.add(TREND, 2, "R-trend-off", hold="off")
        s.registry.add(MEAN, 1, "R-mean-off-warned", warnings=1, hold="off")
        rows = await s.supervisor.qualification([(TREND, 2), (MEAN, 1)], (SYMBOL,))
        by_key = {(r.name, r.version): r for r in rows}
        assert by_key[(TREND, 2)].qualified and by_key[(TREND, 2)].run_id == "R-trend-off"
        assert not by_key[(MEAN, 1)].qualified
        assert by_key[(MEAN, 1)].cause == CAUSE_WARNINGS
        await s.supervisor.qualify([AllowRequest(name=TREND, version=2)], (SYMBOL,))  # no raise
    finally:
        await s.close()
