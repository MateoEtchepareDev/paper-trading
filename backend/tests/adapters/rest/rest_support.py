"""Service builders for the REST tests, over the same fakes as the MCP tests."""

from collections.abc import Sequence
from pathlib import Path

from application.fakes import FakeClock
from application.test_run_backtest import NOW, FakeSandbox, build_market

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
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
