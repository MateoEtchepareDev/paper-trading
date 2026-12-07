"""The wired application services. Inbound adapters (MCP, REST) receive this and nothing else."""

from dataclasses import dataclass

from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import SandboxPort
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy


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
    max_live_runs: int = 3
    admin_token: str = ""
    allowed_hosts: tuple[str, ...] = ()
    open_url: str | None = None
