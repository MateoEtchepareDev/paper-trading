"""F11 use cases: strategy versions, repeat, interrupted runs, list and compare rules."""

from dataclasses import replace

import pytest

from application.fakes import FakeClock
from application.test_run_backtest import END, NOW, START, FakeSandbox, build_market
from papertrading.adapters.outbound.storage.memory import MemoryRunStore, MemoryStrategyStore
from papertrading.application.ports import RunQuery
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import (
    BacktestRequest,
    CompareRuns,
    ListRuns,
    RunRecord,
    RunRegistry,
    RunStatus,
    best_by_sharpe,
    differences,
)
from papertrading.application.strategies import StrategyService, parse_ref
from papertrading.domain.errors import DomainError, ErrorInfo

CODE_V1 = "def on_candle(ctx):\n    pass\n"
CODE_V2 = "def on_candle(ctx):\n    ctx.log('v2')\n"


def ids():  # type: ignore[no-untyped-def]
    counter = iter(range(1, 10_000))
    return lambda: f"r-{next(counter):08x}"


def stack(
    store: MemoryRunStore | None = None,
    sandbox: FakeSandbox | None = None,
) -> tuple[RunBacktest, RunRegistry, StrategyService, FakeSandbox]:
    market = build_market()
    fake = sandbox or FakeSandbox()
    clock = FakeClock(NOW).__call__
    registry = RunRegistry(new_id=ids(), store=store or MemoryRunStore())
    backtests = RunBacktest(market, fake, registry, clock)
    strategies = StrategyService(MemoryStrategyStore(), fake, market, clock)
    return backtests, registry, strategies, fake


def request(code: str = CODE_V1, **changes: object) -> BacktestRequest:
    base = BacktestRequest(code=code, symbol="BTCUSDT", timeframe="1h", start=START, end=END)
    return replace(base, **changes)  # type: ignore[arg-type]


async def test_save_same_code_twice_returns_the_same_version() -> None:
    _, _, strategies, _ = stack()
    first = await strategies.save("momentum", CODE_V1)
    again = await strategies.save("momentum", CODE_V1)
    assert (first.version, first.created) == (1, True)
    assert (again.version, again.created) == (1, False)


async def test_changed_code_gives_the_next_version_and_refs_resolve() -> None:
    _, _, strategies, _ = stack()
    await strategies.save("momentum", CODE_V1)
    second = await strategies.save("momentum", CODE_V2, note="log it")
    assert second.version == 2
    latest = await strategies.resolve("momentum")
    first = await strategies.resolve("momentum@1")
    assert (latest.version, latest.code) == (2, CODE_V2)
    assert (first.version, first.code) == (1, CODE_V1)


async def test_unknown_version_is_strategy_not_found() -> None:
    _, _, strategies, _ = stack()
    await strategies.save("momentum", CODE_V1)
    with pytest.raises(DomainError) as info:
        await strategies.resolve("momentum@9")
    assert info.value.info.code == "strategy_not_found"


async def test_broken_code_is_not_saved_and_keeps_the_load_error() -> None:
    load_error = DomainError(
        ErrorInfo(
            code="strategy_exception",
            message="SyntaxError: invalid syntax",
            hint="fix the syntax",
            details={"line": "3"},
        )
    )
    _, _, strategies, _ = stack(sandbox=FakeSandbox(load_error=load_error))
    with pytest.raises(DomainError) as info:
        await strategies.save("broken", "def (:")
    assert info.value.info.details["line"] == "3"
    with pytest.raises(DomainError):
        await strategies.resolve("broken")


def test_ref_parsing_and_name_rules() -> None:
    assert parse_ref("momentum").version is None
    assert parse_ref("momentum@3").version == 3
    for bad in ("", "has space", "a@", "a@0", "a@x", "x" * 65):
        with pytest.raises(DomainError) as info:
            parse_ref(bad)
        assert info.value.info.code == "invalid_request"
        assert info.value.info.hint


async def test_run_from_saved_strategy_records_name_and_version() -> None:
    backtests, _, strategies, _ = stack()
    await strategies.save("momentum", CODE_V1)
    resolved = await strategies.resolve("momentum")
    record = await backtests.execute(
        request(resolved.code, strategy=resolved.name, strategy_version=resolved.version)
    )
    assert record.status is RunStatus.DONE
    assert (record.request.strategy, record.request.strategy_version) == ("momentum", 1)


async def test_repeating_a_run_gives_the_same_fingerprint_and_metrics() -> None:
    backtests, _, _, _ = stack()
    first = await backtests.execute(request())
    second = await backtests.execute(replace(first.request))
    assert first.fingerprint is not None
    assert second.fingerprint == first.fingerprint
    assert second.metrics == first.metrics


async def test_interrupted_runs_are_failed_after_restart() -> None:
    store = MemoryRunStore()
    _, registry, _, _ = stack(store=store)
    stuck = registry.create(request(), queued_at=NOW)
    stuck.status = RunStatus.RUNNING
    await registry.save(stuck)
    queued = registry.create(request(), queued_at=NOW)
    await registry.save(queued)

    restarted = RunRegistry(store=store)
    assert await restarted.recover() == 2
    for run_id in (stuck.run_id, queued.run_id):
        record = await restarted.find(run_id)
        assert record is not None
        assert record.status is RunStatus.FAILED
        assert record.error is not None
        assert record.error.code == "run_interrupted"
        assert record.error.hint == "run it again with run_backtest"


async def test_list_runs_rejects_bad_sort_limit_and_status() -> None:
    _, registry, _, _ = stack()
    lister = ListRuns(registry)
    for query in (
        RunQuery(sort="pnl"),
        RunQuery(limit=0),
        RunQuery(limit=101),
        RunQuery(offset=-1),
        RunQuery(status="maybe"),
        RunQuery(timeframe="2h"),
    ):
        with pytest.raises(DomainError) as info:
            await lister.execute(query)
        assert info.value.info.code == "invalid_request"


async def test_compare_needs_two_to_ten_known_runs() -> None:
    backtests, registry, _, _ = stack()
    run = await backtests.execute(request())
    comparer = CompareRuns(registry)
    for ids_ in ([run.run_id], [run.run_id] * 11, [run.run_id] * 2):
        with pytest.raises(DomainError) as info:
            await comparer.execute(ids_)
        assert info.value.info.code == "invalid_request"
    with pytest.raises(DomainError) as missing:
        await comparer.execute([run.run_id, "r-00000000"])
    assert missing.value.info.code == "run_not_found"


async def test_differences_and_best_by_sharpe() -> None:
    backtests, _, _, _ = stack()
    same = await backtests.execute(request())
    other_params = await backtests.execute(request(params={"lookback": 5}))
    assert differences([same, same]) == []
    assert differences([same, other_params]) == ["params"]
    best = best_by_sharpe([same, other_params])
    assert best in (same.run_id, other_params.run_id)
    assert best_by_sharpe([RunRecord("r-1", request())]) is None
