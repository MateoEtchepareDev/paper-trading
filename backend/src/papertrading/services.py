"""The wired application services. Inbound adapters (MCP, REST) receive this and nothing else."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from papertrading.application.agent_reports import AgentReports
from papertrading.application.agent_runner import AgentRunner
from papertrading.application.agent_tokens import AgentTokens
from papertrading.application.agents import AgentService
from papertrading.application.alerts import AlertService
from papertrading.application.algo_orders import AlgoService
from papertrading.application.bots import BotService
from papertrading.application.briefing import BriefingService
from papertrading.application.events import EventFeed
from papertrading.application.fee_settings import FeeSettings
from papertrading.application.funding_arb_live import FundingArbLive
from papertrading.application.futures_brackets import BracketService
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.futures_settings import FuturesSettingsService
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.live_control import LiveControl
from papertrading.application.margin import MarginService
from papertrading.application.margin_orders import MarginOrders
from papertrading.application.market_data import MarketDataService
from papertrading.application.model_settings import ModelSettingsService
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import SandboxPort
from papertrading.application.replay import ReplayService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.application.supervisor import Supervisor
from papertrading.application.sweeps import SweepService
from papertrading.application.tickers import TickerService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService


def build_bot_service(services: "Services") -> BotService:
    return BotService(
        services.strategies,
        services.backtests,
        services.live,
        services.market,
        services.agents,
        services.tickers,
        services.funding,
    )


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
    paper: PaperBook | None = None
    trading: Trading | None = None
    wallets: WalletService | None = None
    live: LiveControl | None = None
    feed: EventFeed | None = None
    alerts: AlertService | None = None
    fees: FeeSettings | None = None
    briefing: BriefingService | None = None
    agents: AgentService | None = None
    runner: AgentRunner | None = None
    supervisor: Supervisor | None = None
    agent_tokens: AgentTokens | None = None
    reports: AgentReports | None = None
    model_settings: ModelSettingsService | None = None
    futures_settings: FuturesSettingsService | None = None
    exchange_closers: tuple[Callable[[], Awaitable[None]], ...] = ()
    tickers: TickerService | None = None
    sweeps: SweepService | None = None
    futures: FuturesLive | None = None
    brackets: BracketService | None = None
    algos: AlgoService | None = None
    replay: ReplayService | None = None
    margin: MarginService | None = None
    margin_orders: MarginOrders | None = None
    funding: FundingArbLive | None = None
