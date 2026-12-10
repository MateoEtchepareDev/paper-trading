"""Bar replay fixtures (F27): five hourly BTCUSDT bars with closes 60,000 to 60,800, a rig over
them, and the full service set for the REST and MCP tests.

Bars (time T0 + (k - 1) hours for bar bk): b1 60,000, b2 60,200, b3 60,400, b4 60,600, b5 60,800.
Lows and highs are set so that every close is inside its bar. b4 has low 59,900 (the tests fill
a limit buy at 60,000 on it) and high 60,650.
"""

import itertools
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from domain.fixtures import BTCUSDT

from application.f22_support import ADMIN_TOKEN
from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from application.test_run_backtest import FakeSandbox
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.replay_store import SqliteReplayStore
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.replay import ReplayService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.domain.models import Candle
from papertrading.services import Services

T0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC, on an hour
HOUR = TIMEFRAME_MS["1h"]
MINUTE = TIMEFRAME_MS["1m"]
NOW = T0 + 10 * HOUR
SYMBOL = "BTCUSDT"

BARS = (
    Candle(t=T0 + 0 * HOUR, o=60000.0, h=60100.0, l=59900.0, c=60000.0, v=10.0),
    Candle(t=T0 + 1 * HOUR, o=60000.0, h=60250.0, l=59950.0, c=60200.0, v=10.0),
    Candle(t=T0 + 2 * HOUR, o=60200.0, h=60450.0, l=60100.0, c=60400.0, v=10.0),
    Candle(t=T0 + 3 * HOUR, o=60400.0, h=60650.0, l=59900.0, c=60600.0, v=10.0),
    Candle(t=T0 + 4 * HOUR, o=60600.0, h=60850.0, l=60550.0, c=60800.0, v=10.0),
)
END = T0 + 5 * HOUR  # the stored range is bars b1 to b5


@dataclass
class ReplayRig:
    db: Database
    market: MarketDataService
    registry: RunRegistry
    clock: FakeClock
    sandbox: FakeSandbox
    guard: GuardService

    def service(self) -> ReplayService:
        """A new service over the same database: its state is rebuilt from the stored events."""
        ids = (f"p-{n:06d}" for n in itertools.count(1))
        return ReplayService(
            SqliteReplayStore(self.db),
            self.market,
            self.registry,
            self.clock.__call__,
            new_id=lambda: next(ids),
        )


async def build_rig(db_path: Path, extra: dict[str, list[Candle]] | None = None) -> ReplayRig:
    source = FakeSource({SYMBOL: BTCUSDT}, NOW)
    source.add(SYMBOL, "1h", list(BARS))
    for timeframe, candles in (extra or {}).items():
        source.add(SYMBOL, timeframe, candles)
    clock = FakeClock(NOW)
    market = MarketDataService(source, MemoryCandleStore(), MemorySymbolStore(), clock=clock)
    await market.download(SYMBOL, "1h", T0, END)
    db = Database(db_path)
    registry = RunRegistry(store=SqliteRunStore(db))
    guard = GuardService(SqliteGuardStore(db), market, clock.__call__)
    return ReplayRig(db, market, registry, clock, FakeSandbox(), guard)


def services_for(rig: ReplayRig) -> Services:
    """The full service set over the rig, for the REST and MCP surfaces."""
    clock = rig.clock.__call__
    strategies = StrategyService(SqliteStrategyStore(rig.db), rig.sandbox, rig.market, clock)
    return Services(
        market=rig.market,
        sandbox=rig.sandbox,
        registry=rig.registry,
        jobs=JobRunner(),
        guide=GetGuide("guide text", {}, rig.market, rig.guard),
        validate=ValidateStrategy(rig.market, rig.sandbox, clock, rig.guard),
        backtests=RunBacktest(rig.market, rig.sandbox, rig.registry, clock, rig.guard),
        strategies=strategies,
        max_wait_s=600.0,
        guard=rig.guard,
        max_live_runs=3,
        admin_token=ADMIN_TOKEN,
        allowed_hosts=(),
        replay=rig.service(),
    )


def minute_candles(hour_start: int, price: float) -> list[Candle]:
    """Sixty one-minute candles inside one hour, all at `price`."""
    return [
        Candle(t=hour_start + i * MINUTE, o=price, h=price, l=price, c=price, v=1.0)
        for i in range(60)
    ]


def error_code(exc: BaseException) -> str:
    info: Any = getattr(exc, "info", None)
    return "" if info is None else str(info.code)
