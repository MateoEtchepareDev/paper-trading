"""F12 application rules: attempts (AC2), the frozen holdout (AC4) and validate_on_holdout (AC5)."""

from dataclasses import dataclass, replace

import pytest
from domain.fixtures import BTCUSDT

from application.fakes import (
    FakeClock,
    FakeSource,
    MemoryCandleStore,
    MemorySymbolStore,
)
from application.test_run_backtest import (
    END,
    HOUR,
    NOW,
    SIM,
    START,
    T0,
    WARM,
    FakeSandbox,
    build_market,
    wave_candles,
)
from papertrading.adapters.outbound.storage.memory import MemoryGuardStore, MemoryRunStore
from papertrading.application.guard import GuardService
from papertrading.application.market_data import MarketDataService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRecord, RunRegistry, RunStatus
from papertrading.application.strategies import ValidateStrategy
from papertrading.application.validate_holdout import HoldoutCheck, ValidateOnHoldout
from papertrading.domain.errors import DomainError
from papertrading.domain.models import Candle

CODE = "def on_candle(ctx):\n    pass\n"
OTHER_CODE = "def on_candle(ctx):\n    ctx.log('other')\n"
# Stored candles run from T0 to T0 + 699 h. A 20% share of that span, rounded down to the hour.
FROZEN_CUTOFF = T0 + 559 * HOUR


def ids():  # type: ignore[no-untyped-def]
    counter = iter(range(1, 10_000))
    return lambda: f"r-{next(counter):08x}"


@dataclass
class Rig:
    backtests: RunBacktest
    guard: GuardService
    store: MemoryGuardStore
    market: MarketDataService
    holdout: ValidateOnHoldout


async def stack(holdout_pct: float | None = 20.0) -> Rig:
    """The user has downloaded the whole history first, so the cutoff comes from all of it."""
    market = build_market()
    await market.download("BTCUSDT", "1h", T0, NOW)
    store = MemoryGuardStore()
    clock = FakeClock(NOW).__call__
    guard = GuardService(store, market, clock)
    if holdout_pct is not None:
        guard.set_holdout_pct(holdout_pct)
    registry = RunRegistry(new_id=ids(), store=MemoryRunStore())
    backtests = RunBacktest(market, FakeSandbox(), registry, clock, guard)
    holdout = ValidateOnHoldout(market, backtests, registry, guard)
    return Rig(backtests, guard, store, market, holdout)


def request(code: str = CODE, **changes: object) -> BacktestRequest:
    base = BacktestRequest(code=code, symbol="BTCUSDT", timeframe="1h", start=START, end=END)
    return replace(base, **changes)  # type: ignore[arg-type]


def attempts_on(record: RunRecord) -> int | None:
    return None if record.metrics is None else record.metrics.attempts


# AC2: attempts


async def test_the_same_run_twice_counts_once() -> None:
    rig = await stack(holdout_pct=None)
    first = await rig.backtests.execute(request())
    second = await rig.backtests.execute(request())
    assert (attempts_on(first), attempts_on(second)) == (1, 1)


async def test_a_parameter_change_adds_one_attempt() -> None:
    rig = await stack(holdout_pct=None)
    await rig.backtests.execute(request())
    changed = await rig.backtests.execute(request(params={"fast": 5}))
    assert attempts_on(changed) == 2


async def test_renaming_the_strategy_adds_nothing() -> None:
    rig = await stack(holdout_pct=None)
    await rig.backtests.execute(request(strategy="alpha", strategy_version=1))
    renamed = await rig.backtests.execute(request(strategy="beta", strategy_version=1))
    assert attempts_on(renamed) == 1


async def test_a_run_on_a_non_overlapping_period_does_not_count() -> None:
    rig = await stack(holdout_pct=None)
    early = await rig.backtests.execute(request(start=START, end=START + 100 * HOUR))
    late = await rig.backtests.execute(request(start=START + 100 * HOUR, end=END))
    assert (attempts_on(early), attempts_on(late)) == (1, 1)


async def test_a_reset_starts_from_one_again_and_keeps_the_old_attempts() -> None:
    rig = await stack(holdout_pct=None)
    await rig.backtests.execute(request())
    await rig.backtests.execute(request(params={"fast": 5}))
    assert rig.guard.reset_attempts() == 2
    after = await rig.backtests.execute(request())
    assert attempts_on(after) == 1
    assert len(rig.store.attempts_overlapping(1, "BTCUSDT", "1h", START, END)) == 2


async def test_a_run_without_bars_is_not_an_attempt() -> None:
    rig = await stack(holdout_pct=None)
    record = await rig.backtests.execute(request(start=T0 + 750 * HOUR, end=T0 + 800 * HOUR))
    assert record.status is RunStatus.FAILED
    assert (
        rig.store.attempts_overlapping(1, "BTCUSDT", "1h", T0 + 750 * HOUR, T0 + 800 * HOUR) == []
    )


# AC4: holdout


async def test_the_cutoff_is_frozen_at_the_first_use_and_the_run_ends_there() -> None:
    rig = await stack()
    record = await rig.backtests.execute(request())
    assert record.status is RunStatus.DONE
    assert rig.guard.cutoffs() == [("BTCUSDT", "1h", FROZEN_CUTOFF)]
    assert record.request.end == FROZEN_CUTOFF
    assert any("end clipped" in w for w in record.warnings)


async def test_a_period_entirely_after_the_cutoff_is_refused() -> None:
    rig = await stack()
    with pytest.raises(DomainError) as info:
        await rig.backtests.start(request(start=FROZEN_CUTOFF + HOUR, end=END))
    assert info.value.info.code == "holdout_period"
    assert "hides data from" in (info.value.info.hint or "")


async def test_validate_strategy_never_sees_candles_after_the_cutoff() -> None:
    seen: list[int] = []

    def recorder(candle: Candle, view: object) -> list[dict[str, object]]:
        seen.append(candle.t)
        return []

    rig = await stack()
    validate = ValidateStrategy(
        rig.market, FakeSandbox(strategy=recorder), FakeClock(NOW).__call__, rig.guard
    )
    result = await validate.execute(CODE, "BTCUSDT", "1h")
    assert result.ok
    assert seen and max(seen) < FROZEN_CUTOFF
    assert result.note is not None


async def test_later_downloads_do_not_move_the_cutoff() -> None:
    full = wave_candles(WARM + SIM + 100)
    source = FakeSource({"BTCUSDT": BTCUSDT}, NOW)
    source.add("BTCUSDT", "1h", full[: WARM + SIM])
    market = MarketDataService(source, MemoryCandleStore(), MemorySymbolStore(), FakeClock(NOW))
    await market.download("BTCUSDT", "1h", T0, NOW)
    guard = GuardService(MemoryGuardStore(), market, FakeClock(NOW).__call__)
    guard.set_holdout_pct(20.0)
    first = guard.cutoff_for("BTCUSDT", "1h")
    assert first == FROZEN_CUTOFF
    source.add("BTCUSDT", "1h", full)
    await market.download("BTCUSDT", "1h", T0, END + 100 * HOUR)
    assert guard.cutoff_for("BTCUSDT", "1h") == first


async def test_changing_the_share_clears_the_cutoffs_and_the_same_value_keeps_them() -> None:
    rig = await stack()
    await rig.backtests.execute(request())
    assert rig.guard.cutoffs()
    assert rig.guard.set_holdout_pct(20.0) is False
    assert rig.guard.cutoffs()
    assert rig.guard.set_holdout_pct(10.0) is True
    assert rig.guard.cutoffs() == []


async def test_the_share_must_be_below_100() -> None:
    rig = await stack(holdout_pct=None)
    with pytest.raises(DomainError) as info:
        rig.guard.set_holdout_pct(100.0)
    assert info.value.info.code == "invalid_request"


# AC5: validate_on_holdout


async def test_validate_on_holdout_runs_the_same_code_and_counts_the_looks() -> None:
    rig = await stack()
    source = await rig.backtests.execute(request(code=OTHER_CODE, params={"fast": 3}))
    first: HoldoutCheck = await rig.holdout.execute(source.run_id)
    assert first.holdout.kind == "holdout"
    assert first.holdout.source_run_id == source.run_id
    assert first.holdout.request.start == FROZEN_CUTOFF
    assert first.holdout.request.code == source.request.code
    assert first.holdout.request.params == source.request.params
    assert first.looks == 1
    assert not any("has been used" in w for w in first.warnings)
    second = await rig.holdout.execute(source.run_id)
    assert second.looks == 2
    assert any("has been used 2 times" in w for w in second.warnings)


async def test_validate_on_holdout_refuses_when_the_holdout_is_off() -> None:
    rig = await stack()
    source = await rig.backtests.execute(request())
    rig.guard.set_holdout_pct(0.0)
    with pytest.raises(DomainError) as info:
        await rig.holdout.execute(source.run_id)
    assert info.value.info.code == "holdout_off"
    assert "app settings" in (info.value.info.hint or "")


async def test_validate_on_holdout_rejects_a_holdout_run_as_the_source() -> None:
    rig = await stack()
    source = await rig.backtests.execute(request())
    check = await rig.holdout.execute(source.run_id)
    with pytest.raises(DomainError) as info:
        await rig.holdout.execute(check.holdout.run_id)
    assert info.value.info.code == "invalid_request"


async def test_a_holdout_look_marks_the_same_code_as_checked() -> None:
    rig = await stack()
    source = await rig.backtests.execute(request())
    assert any("not yet checked" in w for w in source.warnings)
    await rig.holdout.execute(source.run_id)
    again = await rig.backtests.execute(request())
    assert not any("not yet checked" in w for w in again.warnings)


async def test_the_first_use_downloads_up_to_now_before_freezing() -> None:
    market = build_market()
    await market.download("BTCUSDT", "1h", T0, T0 + 300 * HOUR)
    clock = FakeClock(NOW).__call__
    guard = GuardService(MemoryGuardStore(), market, clock)
    guard.set_holdout_pct(20.0)
    registry = RunRegistry(new_id=ids(), store=MemoryRunStore())
    backtests = RunBacktest(market, FakeSandbox(), registry, clock, guard)
    record = await backtests.execute(request())
    assert record.status is RunStatus.DONE
    assert guard.cutoffs() == [("BTCUSDT", "1h", FROZEN_CUTOFF)]
