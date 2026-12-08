"""F21 gap 1: a Rebalancing backtest is a saved run like any backtest (F12): it has a run_id, is
listed by list_runs, counts as an attempt on the same guard path, and clips to the holdout of
every coin. The numbers are the simulator's (test_f21_rebalance), read back from the run."""

from decimal import Decimal

import pytest

from application.f21_rebalance_support import INFOS, _NoSandbox
from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from papertrading.adapters.outbound.storage.memory import MemoryGuardStore, MemoryRunStore
from papertrading.application.bots import BotService
from papertrading.application.guard import GuardService
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import RunQuery
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry, RunStatus
from papertrading.domain.models import Candle

D = Decimal
HOUR = 3_600_000
T0 = 1_700_000_000_000 // HOUR * HOUR
END = T0 + 40 * HOUR
NOW = END + HOUR
COINS = [
    {"coin": "BTC", "allocation": "50"},
    {"coin": "ETH", "allocation": "30"},
    {"coin": "BNB", "allocation": "20"},
]
RAW = {
    "investment": "1000",
    "coins": COINS,
    "trigger_type": "threshold",
    "threshold": "2",
}


def _closes(symbol: str) -> list[float]:
    """Forty hourly closes that wander, so the threshold trigger rebalances several times."""
    wobble = {"BTCUSDT": (20000, 300, 7), "ETHUSDT": (1000, 20, 5), "BNBUSDT": (300, 15, 3)}
    base, step, period = wobble[symbol]
    return [float(base + (k % period) * step) for k in range(40)]


# Four hourly closes by hand (BTC, ETH, BNB), the path of test_f21_rebalance.
HAND_CLOSES = {
    "BTCUSDT": [20000.0, 22000.0, 22000.0, 24000.0],
    "ETHUSDT": [1000.0, 1000.0, 1000.0, 1100.0],
    "BNBUSDT": [300.0, 300.0, 300.0, 330.0],
}


class Rig:
    def __init__(
        self, holdout_pct: float = 0.0, closes: dict[str, list[float]] | None = None
    ) -> None:
        source = FakeSource(INFOS, NOW)
        for symbol in INFOS:
            series = _closes(symbol) if closes is None else closes[symbol]
            candles = [
                Candle(t=T0 + k * HOUR, o=c, h=c, l=c, c=c, v=1.0) for k, c in enumerate(series)
            ]
            source.add(symbol, "1h", candles)
        clock = FakeClock(NOW)
        self.market = MarketDataService(source, MemoryCandleStore(), MemorySymbolStore(), clock)
        self.guard = GuardService(
            MemoryGuardStore(), self.market, clock.__call__, initial_holdout_pct=holdout_pct
        )
        self.registry = RunRegistry(store=MemoryRunStore())
        backtests = RunBacktest(
            self.market,
            _NoSandbox(),
            self.registry,
            clock.__call__,
            self.guard,  # type: ignore[arg-type]
        )
        self.bots = BotService(None, backtests, None, self.market)  # type: ignore[arg-type]


async def test_rebalance_backtest_is_a_saved_run_listed_by_list_runs() -> None:
    rig = Rig()
    record, result = await rig.bots.rebalance_backtest(RAW, T0, END)

    assert result is not None
    assert record.status is RunStatus.DONE
    assert record.run_id
    assert record.kind == "backtest"
    assert record.request.strategy == "bot.rebalance"
    assert record.bars == len(result.equity_curve) == 40
    assert record.equity_curve[-1].equity == result.final_value
    assert len(record.fills) == len(result.fills) > 3
    rows, total = await rig.registry.search(RunQuery())
    assert total == 1
    assert [row.run_id for row in rows] == [record.run_id]


async def test_each_rebalance_backtest_counts_as_an_attempt_on_the_guard() -> None:
    rig = Rig()
    first, _ = await rig.bots.rebalance_backtest(RAW, T0, END)
    assert first.metrics is not None
    assert first.metrics.attempts == 1

    # The same settings over the same period are the same attempt (the guard keys attempts by
    # code, params, settings and period), so the count stays at 1 while the run is listed.
    second, _ = await rig.bots.rebalance_backtest(RAW, T0, END)
    assert second.metrics is not None
    assert second.metrics.attempts == 1
    _, runs = await rig.registry.search(RunQuery())
    assert runs == 2

    # Other settings are another attempt over the same period.
    third, _ = await rig.bots.rebalance_backtest({**RAW, "threshold": "5"}, T0, END)
    assert third.metrics is not None
    assert third.metrics.attempts == 2


async def test_the_holdout_of_any_coin_clips_the_rebalance_period() -> None:
    # A 50% holdout freezes a cutoff per coin from its stored candles: the run ends at the
    # earliest cutoff, so no coin's holdout is simulated.
    rig = Rig(holdout_pct=50.0)
    record, result = await rig.bots.rebalance_backtest(RAW, T0, END)

    assert result is not None
    assert record.request.end < END
    assert any("end clipped" in warning for warning in record.warnings)
    assert record.bars < 40


async def test_a_rebalance_without_candles_fails_as_a_run_and_is_not_counted() -> None:
    rig = Rig()
    record, result = await rig.bots.rebalance_backtest(RAW, T0 - 100 * HOUR, T0 - 50 * HOUR)

    assert result is None
    assert record.status is RunStatus.FAILED
    assert record.error is not None
    assert record.error.code == "no_data"
    assert record.metrics is None


async def test_buy_and_hold_return_is_the_whole_allocation_not_the_first_coin() -> None:
    # Hand numbers, with the 0.1% taker fee taken in base (test_f21_rebalance):
    # the initial allocation is BTC 0.025 (500 quote), ETH 0.3 (300), BNB 0.633 (189.9); cash 10.1.
    # Held to the last close: BTC 0.024975 * 24,000 = 599.4; ETH 0.2997 * 1,100 = 329.67;
    # BNB 0.632367 * 330 = 208.68111; cash 10.1. Total 1,147.85111: +14.785111%.
    # BTC alone, the first coin, would be +20%.
    rig = Rig(closes=HAND_CLOSES)
    record, result = await rig.bots.rebalance_backtest(RAW, T0, T0 + 4 * HOUR)

    assert result is not None
    assert result.hold_value == D("1147.85111")
    assert record.metrics is not None
    assert record.metrics.buy_and_hold_return_pct == pytest.approx(14.785111, abs=1e-6)
