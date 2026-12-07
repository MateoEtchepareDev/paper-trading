import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI

from papertrading import __version__
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.tools import BacktestTools
from papertrading.adapters.outbound.guide_files import load_examples, load_guide
from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.sandbox.session import SandboxPortAdapter
from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.adapters.outbound.storage.symbol_store import JsonSymbolInfoStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import SandboxPort
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.config import Settings, get_settings
from pt_protocol.address import parse_address


@dataclass(frozen=True)
class Services:
    market: MarketDataService
    sandbox: SandboxPort
    registry: RunRegistry
    jobs: JobRunner
    guide: GetGuide
    validate: ValidateStrategy
    backtests: RunBacktest
    strategies: StrategyService
    max_wait_s: float
    guard: GuardService | None = None


def _now_ms() -> int:
    return int(time.time() * 1000)


def build_services(settings: Settings) -> Services:
    clock = _now_ms
    market = MarketDataService(
        CcxtBinanceSource(),
        ParquetCandleStore(settings.data_dir),
        JsonSymbolInfoStore(settings.data_dir),
        clock=clock,
    )
    sandbox = SandboxPortAdapter(parse_address(settings.sandbox_address))
    db = Database(settings.data_dir / "papertrading.db")
    registry = RunRegistry(store=SqliteRunStore(db))
    guard = GuardService(
        SqliteGuardStore(db), market, clock, initial_holdout_pct=settings.holdout_pct
    )
    return Services(
        market=market,
        sandbox=sandbox,
        registry=registry,
        jobs=JobRunner(),
        guide=GetGuide(load_guide(), load_examples(), market, guard),
        validate=ValidateStrategy(market, sandbox, clock, guard),
        backtests=RunBacktest(market, sandbox, registry, clock, guard),
        strategies=StrategyService(SqliteStrategyStore(db), sandbox, market, clock),
        max_wait_s=float(settings.backtest_max_wait_s),
        guard=guard,
    )


def build_tools(services: Services) -> BacktestTools:
    return BacktestTools(
        services.guide,
        services.market,
        services.validate,
        services.backtests,
        services.registry,
        services.jobs,
        services.max_wait_s,
        services.strategies,
        services.guard,
    )


def create_app(services: Services | None = None) -> FastAPI:
    deps = services if services is not None else build_services(get_settings())
    mcp_server = build_mcp_server(build_tools(deps))
    mcp_app = mcp_server.streamable_http_app()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await deps.registry.recover()
        async with mcp_server.session_manager.run():
            yield

    app = FastAPI(title="Paper Trading", version=__version__, lifespan=lifespan)
    app.state.services = deps

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    app.mount("/mcp", mcp_app)
    return app
