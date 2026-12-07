import asyncio
import math
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal

import pytest
from domain.fixtures import BTCUSDT

from application.fakes import (
    FakeClock,
    FakeSource,
    MemoryCandleStore,
    MemorySymbolStore,
)
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRegistry, RunStatus
from papertrading.domain.engine import BacktestSettings, run_backtest
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.models import Candle

HOUR = TIMEFRAME_MS["1h"]
T0 = 1_700_000_000_000 // HOUR * HOUR
WARM = 500
SIM = 200
SYMBOLS = {"BTCUSDT": BTCUSDT}
START = T0 + WARM * HOUR
END = START + SIM * HOUR
NOW = END + 10 * HOUR

Strategy = Callable[[Candle, PortfolioView], Sequence[Mapping[str, object]]]


def wave_candles(count: int) -> list[Candle]:
    candles: list[Candle] = []
    prev = 100.0
    for i in range(count):
        close = 100.0 + 10.0 * math.sin(i / 6.0)
        candles.append(
            Candle(
                t=T0 + i * HOUR,
                o=prev,
                h=max(prev, close) + 1.0,
                l=min(prev, close) - 1.0,
                c=close,
                v=10.0,
            )
        )
        prev = close
    return candles


def flip_flop(candle: Candle, view: PortfolioView) -> list[Mapping[str, object]]:
    """Buy every 20th hour, sell 10 hours later. Stateless, so the same callable can be reused."""
    hour = (candle.t - T0) // HOUR
    if hour % 20 == 0 and view.base_total == 0:
        return [{"side": "BUY", "type": "MARKET", "quantity": "0.5"}]
    if hour % 20 == 10 and view.base_total > 0:
        return [{"side": "SELL", "type": "MARKET", "quantity": str(view.base_total)}]
    return []


class FakeSession:
    def __init__(
        self,
        strategy: Strategy,
        params: Mapping[str, object],
        fail_at: int | None,
        delay_s: float,
    ) -> None:
        self._strategy = strategy
        self._fail_at = fail_at
        self._delay_s = delay_s
        self._calls = 0
        self.params = params
        self.warmup = 0
        self.closed = False

    async def step(
        self, candle: Candle, view: PortfolioView
    ) -> tuple[list[dict[str, object]], list[str]]:
        self._calls += 1
        if self._delay_s:
            await asyncio.sleep(self._delay_s)
        if self._fail_at is not None and self._calls == self._fail_at:
            raise DomainError(
                ErrorInfo(
                    code="strategy_exception",
                    message="ZeroDivisionError: division by zero",
                    hint="guard the division, for example with `if denominator > 0`",
                    details={"line": "12"},
                )
            )
        intents = [dict(item) for item in self._strategy(candle, view)]
        return intents, [f"candle {self._calls}"]

    async def close(self) -> None:
        self.closed = True


class FakeSandbox:
    def __init__(
        self,
        strategy: Strategy = flip_flop,
        *,
        load_error: DomainError | None = None,
        fail_at: int | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self._strategy = strategy
        self._load_error = load_error
        self._fail_at = fail_at
        self._delay_s = delay_s
        self.sessions: list[FakeSession] = []

    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: object,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> FakeSession:
        if self._load_error is not None:
            raise self._load_error
        session = FakeSession(self._strategy, dict(params), self._fail_at, self._delay_s)
        self.sessions.append(session)
        return session


def build_market(candles: Sequence[Candle] = ()) -> MarketDataService:
    source = FakeSource({"BTCUSDT": BTCUSDT}, NOW)
    source.add("BTCUSDT", "1h", list(candles) or wave_candles(WARM + SIM))
    return MarketDataService(source, MemoryCandleStore(), MemorySymbolStore(), clock=FakeClock(NOW))


def build_backtests(sandbox: FakeSandbox, market: MarketDataService | None = None) -> RunBacktest:
    return RunBacktest(
        market or build_market(), sandbox, RunRegistry(), clock=FakeClock(NOW).__call__
    )


def request(**overrides: object) -> BacktestRequest:
    base: dict[str, object] = {
        "code": "builtin:flip_flop",
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "start": START,
        "end": END,
    }
    base.update(overrides)
    return BacktestRequest(**base)  # type: ignore[arg-type]


async def test_run_matches_the_engine_loop_of_f06() -> None:
    backtests = build_backtests(FakeSandbox())
    record = await backtests.execute(request())

    assert record.status is RunStatus.DONE
    bars = [c for c in wave_candles(WARM + SIM) if START <= c.t < END]
    settings = BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": Decimal("10000"), "BTC": Decimal(0)},
        fees=FeeSchedule(),
    )
    direct = run_backtest(bars, settings, SYMBOLS, flip_flop)

    assert len(record.fills) > 0
    assert record.orders == direct.orders
    assert record.fills == direct.fills
    assert record.equity_curve == direct.equity_curve
    assert record.rejected == direct.rejected


async def test_same_request_twice_gives_same_fingerprint_and_metrics() -> None:
    backtests = build_backtests(FakeSandbox())
    first = await backtests.execute(request())
    second = await backtests.execute(request())

    assert first.run_id != second.run_id
    assert first.fingerprint is not None
    assert first.fingerprint == second.fingerprint
    assert first.metrics is not None
    assert first.metrics == second.metrics


async def test_summary_metrics_use_the_base_and_quote_assets() -> None:
    record = await build_backtests(FakeSandbox()).execute(request())

    assert record.quote_asset == "USDT"
    assert record.metrics is not None
    assert record.metrics.final_equity > 0
    assert record.metrics.trades_all.trades == len(record.round_trips)


async def test_warnings_name_weak_evidence_and_unseen_data() -> None:
    record = await build_backtests(FakeSandbox()).execute(request())

    assert any("round trip" in w for w in record.warnings)
    assert any("unseen data" in w for w in record.warnings)


async def test_unknown_symbol_is_a_tool_error() -> None:
    backtests = build_backtests(FakeSandbox())
    with pytest.raises(DomainError) as info:
        await backtests.start(request(symbol="BTCUSD"))
    assert info.value.info.code == "unknown_symbol"
    assert "BTCUSDT" in (info.value.info.hint or "")


async def test_bad_timeframe_is_a_tool_error() -> None:
    with pytest.raises(DomainError) as info:
        await build_backtests(FakeSandbox()).start(request(timeframe="2h"))
    assert info.value.info.code == "invalid_request"
    assert info.value.info.location == "timeframe"


async def test_start_after_end_is_a_tool_error() -> None:
    with pytest.raises(DomainError) as info:
        await build_backtests(FakeSandbox()).start(request(start=END, end=START))
    assert info.value.info.location == "start"


async def test_strategy_syntax_error_at_load_fails_the_run() -> None:
    error = DomainError(
        ErrorInfo(
            code="strategy_syntax",
            message="invalid syntax",
            hint="fix the syntax at the line shown",
            details={"line": "3"},
        )
    )
    record = await build_backtests(FakeSandbox(load_error=error)).execute(request())

    assert record.status is RunStatus.FAILED
    assert record.error is not None
    assert record.error.code == "strategy_syntax"
    assert record.error.details == {"line": "3"}
    assert record.fills == []


async def test_exception_at_candle_50_keeps_partial_results_and_app_keeps_working() -> None:
    backtests = build_backtests(FakeSandbox(fail_at=50))
    record = await backtests.execute(request())

    assert record.status is RunStatus.FAILED
    assert record.error is not None
    assert record.error.code == "strategy_exception"
    assert record.error.hint is not None
    assert record.error.details == {"line": "12"}
    assert len(record.equity_curve) == 50
    assert record.metrics is not None

    good = await build_backtests(FakeSandbox()).execute(request())
    assert good.status is RunStatus.DONE


async def test_long_run_returns_before_finishing_and_finishes_in_background() -> None:
    backtests = build_backtests(FakeSandbox(delay_s=0.01))
    jobs = JobRunner()
    record = await backtests.start(request())

    finished = await jobs.submit(backtests.run(record), max_wait_s=0.2)
    assert finished is False
    assert record.status in (RunStatus.QUEUED, RunStatus.RUNNING)

    for _ in range(600):
        if record.status is RunStatus.DONE:
            break
        await asyncio.sleep(0.05)
    assert record.status is RunStatus.DONE
