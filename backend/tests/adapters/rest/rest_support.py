"""Service builders for the REST tests, over the same fakes as the MCP tests."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from application.f21_rebalance_support import INFOS as COIN_INFOS
from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from application.test_run_backtest import NOW, FakeSandbox, build_market

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.domain.models import Candle
from papertrading.services import Services

ADMIN_TOKEN = "t" * 43
BASE_URL = "http://127.0.0.1:8710"


def make_services(
    db_path: Path,
    holdout_pct: float = 0.0,
    allowed_hosts: Sequence[str] = (),
    admin_token: str = ADMIN_TOKEN,
    sandbox: FakeSandbox | None = None,
) -> Services:
    market = build_market()
    fake = sandbox or FakeSandbox()
    clock = FakeClock(NOW).__call__
    db = Database(db_path)
    registry = RunRegistry(store=SqliteRunStore(db))
    guard = GuardService(SqliteGuardStore(db), market, clock, initial_holdout_pct=holdout_pct)
    return Services(
        market=market,
        sandbox=fake,
        registry=registry,
        jobs=JobRunner(),
        guide=GetGuide(
            "guide text", {"momentum": "def on_candle(ctx):\n    pass\n"}, market, guard
        ),
        validate=ValidateStrategy(market, fake, clock, guard),
        backtests=RunBacktest(market, fake, registry, clock, guard),
        strategies=StrategyService(SqliteStrategyStore(db), fake, market, clock),
        max_wait_s=600.0,
        guard=guard,
        max_live_runs=3,
        admin_token=admin_token,
        allowed_hosts=tuple(allowed_hosts),
    )


COIN_HOUR = 3_600_000
COIN_T0 = 1_700_000_000_000 // COIN_HOUR * COIN_HOUR
COIN_NOW = COIN_T0 + 60 * COIN_HOUR
COIN_BARS = 40
COIN_RAW = {
    "investment": "1000",
    "coins": [
        {"coin": "BTC", "allocation": "50"},
        {"coin": "ETH", "allocation": "30"},
        {"coin": "BNB", "allocation": "20"},
    ],
    "trigger_type": "threshold",
    "threshold": "2",
}


def _coin_closes(symbol: str) -> list[float]:
    base, step, period = {
        "BTCUSDT": (20000, 300, 7),
        "ETHUSDT": (1000, 20, 5),
        "BNBUSDT": (300, 15, 3),
    }[symbol]
    return [float(base + (k % period) * step) for k in range(COIN_BARS)]


def build_coin_market() -> MarketDataService:
    """BTCUSDT, ETHUSDT and BNBUSDT with the same 40 hourly candles, for the rebalance surfaces."""
    source = FakeSource(COIN_INFOS, COIN_NOW)
    for symbol in COIN_INFOS:
        candles = [
            Candle(t=COIN_T0 + k * COIN_HOUR, o=c, h=c, l=c, c=c, v=1.0)
            for k, c in enumerate(_coin_closes(symbol))
        ]
        source.add(symbol, "1h", candles)
    return MarketDataService(source, MemoryCandleStore(), MemorySymbolStore(), FakeClock(COIN_NOW))


def coin_services(db_path: Path) -> Services:
    """Services whose market and backtests know the three coins of the rebalance."""
    services = make_services(db_path)
    market = build_coin_market()
    backtests = RunBacktest(
        market, services.sandbox, services.registry, FakeClock(COIN_NOW).__call__, services.guard
    )
    return replace(services, market=market, backtests=backtests)
