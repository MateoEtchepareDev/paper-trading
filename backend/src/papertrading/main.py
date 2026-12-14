"""Wiring: builds the services from settings, mounts the REST API and /mcp behind the host and
origin guard, and logs the admin link at startup."""

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from papertrading import __version__
from papertrading.adapters.inbound.mcp.agent_tools import AgentTools, BriefingTools
from papertrading.adapters.inbound.mcp.bot_tools import BotTools
from papertrading.adapters.inbound.mcp.event_tools import EventTools
from papertrading.adapters.inbound.mcp.live_tools import LiveTools
from papertrading.adapters.inbound.mcp.margin_tools import MarginTools
from papertrading.adapters.inbound.mcp.replay_tools import ReplayTools
from papertrading.adapters.inbound.mcp.server import SlashlessMcp, build_mcp_server
from papertrading.adapters.inbound.mcp.sweep_tools import SweepTools
from papertrading.adapters.inbound.mcp.tools import BacktestTools
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.inbound.rest.app import API_PREFIX, install_api
from papertrading.adapters.inbound.rest.security import (
    HostOriginGuard,
    allowed_names,
    mcp_transport_security,
    token_hosts,
)
from papertrading.adapters.inbound.rest.static import default_web_dist, install_web, served_root
from papertrading.adapters.outbound.admin_token import load_or_create_admin_token
from papertrading.adapters.outbound.agent_prompts import load_agent_prompt
from papertrading.adapters.outbound.guide_files import load_examples, load_guide
from papertrading.adapters.outbound.market_data.ccxt_futures import CcxtFuturesSource
from papertrading.adapters.outbound.market_data.ccxt_mark import CcxtMarkStream
from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.market_data.ccxt_stream import CcxtBinanceStream, usdm_stream
from papertrading.adapters.outbound.market_data.ccxt_ticker import CcxtBinanceTicker
from papertrading.adapters.outbound.market_data.fake_market import (
    FakeFutures,
    FakeMarket,
    LiveFakeMarkStream,
    fake_yahoo_downloader,
)
from papertrading.adapters.outbound.market_data.yfinance_source import YahooSource
from papertrading.adapters.outbound.model import make_client
from papertrading.adapters.outbound.notify.webhook import HttpxNotifier
from papertrading.adapters.outbound.sandbox.session import SandboxPortAdapter
from papertrading.adapters.outbound.storage.agent_store import SqliteAgentStore
from papertrading.adapters.outbound.storage.algo_store import SqliteAlgoStore
from papertrading.adapters.outbound.storage.brackets_file import load_brackets, save_brackets
from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.adapters.outbound.storage.fetched_ranges import SqliteFetchedRanges
from papertrading.adapters.outbound.storage.funding_arb_store import SqliteFundingArbStore
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.adapters.outbound.storage.margin_rules_file import load_margin_rules_file
from papertrading.adapters.outbound.storage.replay_store import SqliteReplayStore
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.secrets_store import SecretsStore
from papertrading.adapters.outbound.storage.settings_store import SqliteSettingsStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.adapters.outbound.storage.sweep_store import SqliteSweepStore
from papertrading.adapters.outbound.storage.symbol_store import JsonSymbolInfoStore
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.agent_reports import AgentReports
from papertrading.application.agent_runner import AgentRunner
from papertrading.application.agent_tokens import AgentTokens
from papertrading.application.agents import AgentService
from papertrading.application.alerts import AlertService, WebhookSender
from papertrading.application.algo_orders import AlgoService, Venues
from papertrading.application.algo_venues import FuturesAlgoVenue, SpotAlgoVenue
from papertrading.application.briefing import BriefingService
from papertrading.application.events import EventFeed
from papertrading.application.fee_settings import FeeSettings, PersonSettingStore, load_use_bnb
from papertrading.application.funding_arb_live import (
    FundingArbLive,
    FuturesShortLeg,
    MarketRates,
    PaperSpotLeg,
)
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
from papertrading.application.model_settings import ModelSettings, ModelSettingsService
from papertrading.application.paper_book import Catalog, PaperBook
from papertrading.application.ports import (
    MarketDataSource,
    MarketStream,
    ModelClient,
    StreamState,
    StreamStatus,
    TickerSource,
)
from papertrading.application.replay import ReplayService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.application.supervisor import Supervisor
from papertrading.application.sweeps import SweepService
from papertrading.application.tickers import TickerService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.config import Settings, get_settings
from papertrading.domain.agent.builtin import SUPERVISE_PROMPT_VERSION
from papertrading.domain.exchange.fees import USDM_FEES
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.live.events import stream_draft
from papertrading.services import Services, build_bot_service
from pt_protocol.address import TcpAddress, parse_address

logger = logging.getLogger("papertrading")


def _now_ms() -> int:
    return int(time.time() * 1000)


def build_services(settings: Settings) -> Services:
    clock = _now_ms
    source, ticker, stream_factory = _exchange(settings, clock)
    db = Database(settings.data_dir / "papertrading.db")
    futures = FakeFutures(clock) if settings.fake_market else CcxtFuturesSource()
    market = MarketDataService(
        source,
        ParquetCandleStore(settings.data_dir),
        JsonSymbolInfoStore(settings.data_dir),
        clock=clock,
        yahoo=_yahoo(settings, clock),
        fetched=SqliteFetchedRanges(db),
        futures=futures,
    )
    sandbox_address = (
        TcpAddress("127.0.0.1", settings.sandbox_port)
        if settings.sandbox_port is not None
        else parse_address(settings.sandbox_address)
    )
    sandbox = SandboxPortAdapter(sandbox_address)
    settings_store = SqliteSettingsStore(db)
    registry = RunRegistry(store=SqliteRunStore(db))
    guard = GuardService(
        SqliteGuardStore(db), market, clock, initial_holdout_pct=settings.holdout_pct
    )
    token = load_or_create_admin_token(settings.data_dir)
    feed_store = SqliteFeedStore(db)
    feed = EventFeed(feed_store, clock)
    paper = PaperBook(
        SqliteTradingStore(db),
        stream_factory,
        _catalog(market, settings_store),
        clock,
        settings.initial_balances,
        on_stream=_stream_recorder(feed),
        bnb_price=_bnb_price(ticker),
    )
    fees = FeeSettings(settings_store, paper)
    sender = WebhookSender(HttpxNotifier(), feed, feed_store, clock)
    alerts = AlertService(feed_store, feed, paper, ticker, clock, sender)
    strategies = StrategyService(SqliteStrategyStore(db), sandbox, market, clock)
    live = LiveControl(
        paper,
        SqliteLiveStore(db),
        sandbox,
        source,
        strategies,
        clock,
        settings.max_live_runs,
    )
    agent_store = SqliteAgentStore(db)
    agents = AgentService(paper, agent_store, source, clock, live)
    agent_tokens = AgentTokens(agent_store, agent_store, clock)
    alerts.add_on_fire(agents.on_price_alert)
    backtests = RunBacktest(
        market,
        sandbox,
        registry,
        clock,
        guard,
        brackets=lambda: load_brackets(settings.data_dir),
        margin_rules=lambda: load_margin_rules_file(settings.data_dir),
    )
    sweeps = SweepService(SqliteSweepStore(db), backtests, registry, market, sandbox, guard, clock)
    reports = AgentReports(
        agent_store, market, source, live, backtests, strategies, registry, clock
    )
    agents.add_poll_hook(reports.fill_all)
    tickers = TickerService(ticker, clock, source)
    trading = Trading(paper, tickers, agents)
    briefing = BriefingService(trading, WalletService(paper), clock)
    model_settings = ModelSettingsService(
        SqliteSettingsStore(db), SecretsStore(settings.data_dir), _model_client
    )
    supervisor = Supervisor(agents, live, strategies, registry, guard, clock)
    agents.attach_supervisor(supervisor)
    runner = AgentRunner(
        agents,
        briefing,
        trading,
        agent_store,
        model_settings,
        clock,
        load_agent_prompt(),
        supervisor=supervisor,
        supervise_prompt=load_agent_prompt(SUPERVISE_PROMPT_VERSION),
    )
    agents.attach_driver(runner)
    futures_live = FuturesLive(
        SqliteFuturesJournal(db),
        market.symbols,
        lambda: load_brackets(settings.data_dir),
        stream_factory if settings.fake_market else usdm_stream,
        LiveFakeMarkStream(clock) if settings.fake_market else CcxtMarkStream(),
        futures,
        paper.wallets,
        clock,
        paper.persist,
        fees=USDM_FEES,
    )
    agents.attach_futures(futures_live)
    live.attach_futures(futures_live)
    funding = FundingArbLive(
        SqliteFundingArbStore(db),
        PaperSpotLeg(paper, clock),
        FuturesShortLeg(futures_live),
        MarketRates(market),
        market,
        clock,
    )
    margin = MarginService(
        SqliteMarginJournal(db),
        paper,
        db.transaction,
        lambda: load_margin_rules_file(settings.data_dir),
        trading.value_price,
        clock,
        feed.record,
        market.symbols,
        prices=paper,
    )
    margin_orders = MarginOrders(margin, stream_factory, clock)
    algos = AlgoService(
        SqliteAlgoStore(db),
        Venues(
            spot=SpotAlgoVenue(paper),
            futures=FuturesAlgoVenue(lambda: futures_live.service, market.symbols),
        ),
        clock,
    )
    return Services(
        paper=paper,
        trading=trading,
        briefing=briefing,
        exchange_closers=_exchange_closers(source, ticker, futures),
        fees=fees,
        wallets=WalletService(paper, futures_live, margin),
        market=market,
        tickers=tickers,
        sandbox=sandbox,
        registry=registry,
        jobs=JobRunner(),
        guide=GetGuide(load_guide(), load_examples(), market, guard),
        validate=ValidateStrategy(market, sandbox, clock, guard),
        backtests=backtests,
        strategies=strategies,
        max_wait_s=float(settings.backtest_max_wait_s),
        guard=guard,
        max_live_runs=settings.max_live_runs,
        admin_token=token,
        allowed_hosts=tuple(settings.allowed_hosts),
        open_url=f"http://127.0.0.1:{settings.port}/?token={token}",
        live=live,
        feed=feed,
        alerts=alerts,
        agents=agents,
        runner=runner,
        model_settings=model_settings,
        futures_settings=FuturesSettingsService(
            settings_store, lambda: load_brackets(settings.data_dir)
        ),
        brackets=BracketService(
            lambda: load_brackets(settings.data_dir),
            lambda book: save_brackets(settings.data_dir, book),
        ),
        supervisor=supervisor,
        reports=reports,
        agent_tokens=agent_tokens,
        sweeps=sweeps,
        replay=ReplayService(SqliteReplayStore(db), market, registry, clock),
        futures=futures_live,
        algos=algos,
        margin=margin,
        margin_orders=margin_orders,
        funding=funding,
    )


async def _start_margin(margin: MarginService, orders: MarginOrders) -> None:
    """Rebuild the margin accounts from their journal, then start the live margin orders. A
    failure is logged: the app starts without them, and the margin tools report the error."""
    try:
        await margin.start()
        await orders.start()
    except Exception:
        logger.exception("margin accounts did not start")


MARGIN_TICK_S = 5.0


async def _margin_ticker(margin: MarginService) -> None:
    """Check the margin accounts every few seconds: hourly interest, liquidation, margin call."""
    while True:
        try:
            await margin.tick()
        except Exception:
            logger.exception("margin tick failed")
        await asyncio.sleep(MARGIN_TICK_S)


FUNDING_TICK_S = 5.0


async def _start_funding(funding: FundingArbLive) -> None:
    """Restore the funding arbitrage bots that hold legs. A failure is logged: the bots then
    report nothing, and the bot tools say the live side is off."""
    try:
        restored = await funding.start()
    except Exception:
        logger.exception("funding arbitrage bots did not start")
        return
    if restored:
        logger.info("Recovered %d funding arbitrage bot(s)", len(restored))


async def _funding_ticker(funding: FundingArbLive) -> None:
    """Open the waiting funding arbitrage bots at their entry spread and check the shorts."""
    while True:
        try:
            await funding.tick()
        except Exception:
            logger.exception("funding arbitrage tick failed")
        await asyncio.sleep(FUNDING_TICK_S)


async def _start_futures(futures: FuturesLive) -> None:
    """Replay the futures journal, recover the funding, and start the mark loop. A failure is
    logged: the app starts without live futures, and the futures tools report that it is off."""
    try:
        drafts = await futures.start()
    except Exception:
        logger.exception("live futures did not start")
        return
    if drafts:
        logger.info("Live futures: charged %d funding event(s) since the last start", len(drafts))


def _model_client(settings: ModelSettings, key: str | None) -> ModelClient:
    return make_client(
        settings.provider or "",
        settings.base_url or "",
        settings.model or "",
        key,
        settings.context,
        settings.temperature,
        settings.timeout_s,
    )


def _stream_recorder(feed: EventFeed) -> Callable[[StreamStatus], None]:
    def record(status: StreamStatus) -> None:
        stale = status.state is StreamState.STALE
        feed.record([stream_draft(status.symbol, stale, status.time)])

    return record


def _bnb_price(ticker: TickerSource) -> Callable[[], Awaitable[Decimal | None]]:
    """The latest BNBUSDT price from the ticker port, for the BNB fee of USDT-quoted symbols."""

    async def price() -> Decimal | None:
        return (await ticker.fetch_ticker("BNBUSDT")).last

    return price


def _exchange(
    settings: Settings, clock: Callable[[], int]
) -> tuple[MarketDataSource, TickerSource, Callable[[], MarketStream]]:
    """The market source, the ticker source and the book stream: Binance, or the offline test
    market when PT_FAKE_MARKET is set."""
    if settings.fake_market:
        logging.getLogger(__name__).warning(
            "PT_FAKE_MARKET is on: prices, book and trades come from the offline test market, "
            "not from Binance"
        )
        fake = FakeMarket(clock)
        return fake, fake, fake.stream
    return CcxtBinanceSource(), CcxtBinanceTicker(), CcxtBinanceStream


def _exchange_closers(*adapters: object) -> tuple[Callable[[], Awaitable[None]], ...]:
    """The close() of each exchange adapter that holds a client (the offline market holds none)."""
    closers: list[Any] = []
    for adapter in adapters:
        close: Any = getattr(adapter, "close", None)
        if callable(close):
            closers.append(close)
    return tuple(closers)


def _yahoo(settings: Settings, clock: Callable[[], int]) -> YahooSource:
    """Yahoo candles: offline bars when the offline market is on, else yfinance."""
    if settings.fake_market:
        return YahooSource(downloader=fake_yahoo_downloader, clock=clock)
    return YahooSource(clock=clock)


def _is_stock(symbols: Mapping[str, SymbolInfo], symbol: str) -> bool:
    """BNB fee discounts apply to crypto symbols only; stocks pay their own fee preset."""
    info = symbols.get(symbol)
    return info is not None and info.asset_class != "crypto"


def _catalog(
    market: MarketDataService, settings_store: PersonSettingStore
) -> Callable[[], Awaitable[Catalog]]:
    async def load() -> Catalog:
        symbols = await market.symbols()
        use_bnb = load_use_bnb(settings_store)
        fees = {
            s: fee if _is_stock(symbols, s) else replace(fee, use_bnb=use_bnb)
            for s, fee in (await market.fees()).items()
        }
        return symbols, fees

    return load


def build_trading_tools(services: Services) -> TradingTools | None:
    if services.trading is None or services.wallets is None:
        return None
    return TradingTools(
        services.trading,
        services.wallets,
        services.futures,
        services.algos,
        services.margin_orders,
    )


def build_margin_tools(services: Services) -> MarginTools | None:
    if services.margin is None:
        return None
    return MarginTools(services.margin)


def build_live_tools(services: Services) -> LiveTools | None:
    if services.live is None:
        return None
    return LiveTools(services.live, services.supervisor)


def build_replay_tools(services: Services) -> ReplayTools | None:
    if services.replay is None:
        return None
    return ReplayTools(services.replay)


def build_sweep_tools(services: Services) -> SweepTools | None:
    if services.sweeps is None:
        return None
    return SweepTools(services.sweeps, services.strategies)


def build_bot_tools(services: Services) -> BotTools:
    return BotTools(build_bot_service(services))


def build_briefing_tools(services: Services) -> BriefingTools | None:
    if services.briefing is None:
        return None
    return BriefingTools(services.briefing, services.agents)


def build_agent_tools(services: Services) -> AgentTools | None:
    if services.agents is None:
        return None
    return AgentTools(services.agents, services.runner, services.reports)


def build_event_tools(services: Services) -> EventTools | None:
    if services.feed is None or services.alerts is None:
        return None
    return EventTools(services.feed, services.alerts)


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
        services.futures_settings,
        services.futures,
        build_trading_tools(services),
    )


def create_app(services: Services | None = None, web_dist: Path | None = None) -> FastAPI:
    deps = services if services is not None else build_services(get_settings())
    names = allowed_names(deps.allowed_hosts)
    mcp_server = build_mcp_server(
        build_tools(deps),
        mcp_transport_security(names),
        build_trading_tools(deps),
        build_live_tools(deps),
        build_event_tools(deps),
        build_briefing_tools(deps),
        build_agent_tools(deps),
        build_bot_tools(deps),
        build_sweep_tools(deps),
        build_replay_tools(deps),
        build_margin_tools(deps),
    )
    mcp_app = mcp_server.streamable_http_app()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await deps.registry.recover()
        if deps.sweeps is not None:
            await deps.sweeps.recover()
        if deps.paper is not None:
            await deps.paper.resume_if_open()
        margin_ticker: asyncio.Task[None] | None = None
        if deps.margin is not None and deps.margin_orders is not None:
            await _start_margin(deps.margin, deps.margin_orders)
            margin_ticker = asyncio.create_task(_margin_ticker(deps.margin))
        if deps.futures is not None:
            # Futures first: a futures session reattaches to its futures account, which the
            # futures service replays from its journal.
            await _start_futures(deps.futures)
        funding_ticker: asyncio.Task[None] | None = None
        if deps.funding is not None and deps.futures is not None and deps.futures.started:
            # After the futures: a bot's short is on the futures service, which must be running.
            await _start_funding(deps.funding)
            funding_ticker = asyncio.create_task(_funding_ticker(deps.funding))
        if deps.agents is not None:
            # Sessions before the live runs: a child run that settles after a restart returns its
            # funds to its session's sub-wallet, which must be back in place.
            resumed = await deps.agents.recover()
            if resumed:
                logger.info("Recovered %d agent session(s)", len(resumed))
        if deps.live is not None:
            recovered = await deps.live.recover()
            if recovered:
                logger.info("Recovered %d live run(s)", len(recovered))
            deps.live.start_background()
        if deps.agents is not None:
            deps.agents.set_poll_background()
        if deps.alerts is not None:
            await deps.alerts.start()
        if deps.algos is not None:
            deps.algos.start()
        if deps.open_url is not None:
            logger.info("Open the app: %s", deps.open_url)
        async with mcp_server.session_manager.run():
            yield
        if margin_ticker is not None:
            margin_ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await margin_ticker
        if funding_ticker is not None:
            funding_ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await funding_ticker
        if deps.funding is not None:
            await deps.funding.close()
        if deps.briefing is not None:
            await deps.briefing.close()
        for close in deps.exchange_closers:
            await close()
        if deps.alerts is not None:
            await deps.alerts.close()
        if deps.runner is not None:
            await deps.runner.close()
        if deps.agents is not None:
            await deps.agents.close()
        if deps.algos is not None:
            await deps.algos.close()
        if deps.futures is not None:
            await deps.futures.close()
        if deps.margin_orders is not None:
            await deps.margin_orders.close()
        if deps.live is not None:
            await deps.live.close()
        if deps.paper is not None:
            await deps.paper.close()

    app = FastAPI(
        title="Paper Trading",
        version=__version__,
        lifespan=lifespan,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
    )
    app.state.services = deps

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    install_api(app, deps)
    app.mount("/mcp", mcp_app)
    install_web(app, served_root(web_dist or default_web_dist()))
    app.add_middleware(
        HostOriginGuard,
        names=names,
        token_hosts=token_hosts(names),
        resolve_token=deps.agent_tokens.resolve if deps.agent_tokens is not None else None,
    )
    app.add_middleware(SlashlessMcp)
    return app
