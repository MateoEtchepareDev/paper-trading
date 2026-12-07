from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from domain.fixtures import BTCUSDT

from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from application.test_run_backtest import FakeSandbox, wave_candles
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.strategies import VALIDATE_CANDLES, ValidateStrategy
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.models import Candle

HOUR = TIMEFRAME_MS["1h"]
T0 = 1_700_000_000_000 // HOUR * HOUR
NOW = T0 + 800 * HOUR


def build_market() -> MarketDataService:
    source = FakeSource({"BTCUSDT": BTCUSDT}, NOW)
    source.add("BTCUSDT", "1h", wave_candles(800))
    return MarketDataService(source, MemoryCandleStore(), MemorySymbolStore(), FakeClock(NOW))


def always_bad(candle: Candle, view: PortfolioView) -> Sequence[Mapping[str, object]]:
    return [{"side": "BUY", "type": "LIMIT", "quantity": "1"}]


def build_validate(sandbox: FakeSandbox) -> ValidateStrategy:
    return ValidateStrategy(build_market(), sandbox, FakeClock(NOW))


async def test_valid_strategy_runs_on_the_last_300_candles() -> None:
    result = await build_validate(FakeSandbox()).execute("builtin:flip_flop", "BTCUSDT", "1h")

    assert result.ok
    assert result.error is None
    assert result.bars == VALIDATE_CANDLES
    assert result.intents > 0
    assert result.warmup == 0


async def test_params_are_passed_to_the_sandbox() -> None:
    sandbox = FakeSandbox()
    params: dict[str, Any] = {"fast": 5}
    result = await build_validate(sandbox).execute("code", "BTCUSDT", "1h", params)

    assert dict(result.params) == {"fast": 5}
    assert sandbox.sessions[0].params == {"fast": 5}


async def test_runtime_error_is_reported_with_line_and_hint() -> None:
    sandbox = FakeSandbox(fail_at=7)
    result = await build_validate(sandbox).execute("code", "BTCUSDT", "1h")

    assert not result.ok
    assert result.error is not None
    assert result.error.code == "strategy_exception"
    assert result.error.details == {"line": "12"}
    assert sandbox.sessions[0].closed


async def test_load_error_is_raised_for_the_tool_to_show() -> None:
    error = DomainError(
        ErrorInfo(code="strategy_syntax", message="invalid syntax", details={"line": "2"})
    )
    with pytest.raises(DomainError) as info:
        await build_validate(FakeSandbox(load_error=error)).execute("code", "BTCUSDT", "1h")
    assert info.value.info.code == "strategy_syntax"


async def test_first_five_rejected_intents_are_returned() -> None:
    sandbox = FakeSandbox(strategy=always_bad)
    result = await build_validate(sandbox).execute("code", "BTCUSDT", "1h")

    assert result.ok
    assert result.intents == VALIDATE_CANDLES
    assert len(result.rejected) == 5
    assert result.rejected[0].code == "order_shape"


async def test_unknown_symbol_is_a_tool_error() -> None:
    with pytest.raises(DomainError) as info:
        await build_validate(FakeSandbox()).execute("code", "NOPE", "1h")
    assert info.value.info.code == "unknown_symbol"
