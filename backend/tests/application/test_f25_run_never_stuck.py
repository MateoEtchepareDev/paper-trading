"""R-F4: a futures backtest must end as done or failed, never stay "running". A strategy error
and a failure while scoring or a cancellation must still end the run as failed."""

import asyncio

import pytest

from application.f25_support import at, build, market_order, request, series
from papertrading.application.runs import RunStatus
from papertrading.domain.errors import DomainError, ErrorInfo

BUY = {0: [market_order("BUY", "0.1")]}


def raising_strategy(candle, view):  # type: ignore[no-untyped-def]
    raise DomainError(
        ErrorInfo(
            code="strategy_exception", message="ValueError: boom", hint=None, location="strategy"
        )
    )


async def test_strategy_error_in_a_futures_run_marks_it_failed() -> None:
    record = await build(raising_strategy).execute(request(leverage=1))

    assert record.status is RunStatus.FAILED
    assert record.error is not None
    assert record.error.code == "strategy_exception"


async def test_a_failure_while_scoring_still_ends_the_run_as_failed() -> None:
    backtests = build(at(BUY), marks=series(), trades=series())

    def broken_score(record):  # type: ignore[no-untyped-def]
        raise RuntimeError("scoring broke")

    backtests._score = broken_score  # type: ignore[method-assign]
    record = await backtests.execute(request(leverage=1))

    assert record.status is RunStatus.FAILED
    assert record.error is not None
    assert record.error.code == "internal_error"
    assert "scoring broke" in record.error.message
    assert record.timings.get("finished") is not None


async def test_a_cancelled_run_is_saved_as_failed_not_left_running() -> None:
    backtests = build(at(BUY), marks=series(), trades=series())
    record = await backtests.start(request(leverage=1))

    async def cancelled(_: object) -> None:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await backtests.run_with(record, cancelled)

    assert record.status is RunStatus.FAILED
    assert record.error is not None
    assert record.error.code == "interrupted"
