"""F15 MCP tools: the seven trading tools over the paper account (AC1, AC6 source = llm, and the
person-only rule for top-up and reset)."""

from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from application.fakes import FakeClock
from application.paper_support import Clock, book_event, make_book
from application.test_run_backtest import NOW, FakeSandbox, build_market
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult

from papertrading.adapters.inbound.mcp.agent_tools import AgentTools, BriefingTools
from papertrading.adapters.inbound.mcp.event_tools import EventTools
from papertrading.adapters.inbound.mcp.live_tools import LiveTools
from papertrading.adapters.inbound.mcp.margin_tools import MarginTools
from papertrading.adapters.inbound.mcp.replay_tools import ReplayTools
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.tools import BacktestTools, PositionSource
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.outbound.notify.webhook import HttpxNotifier
from papertrading.adapters.outbound.storage.agent_store import SqliteAgentStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.agents import AgentService
from papertrading.application.alerts import AlertService, WebhookSender
from papertrading.application.briefing import BriefingService
from papertrading.application.events import EventFeed
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.live_control import LiveControl
from papertrading.application.margin import MarginService
from papertrading.application.paper_book import PaperBook
from papertrading.application.replay import ReplayService
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.models import OrderType, Side, TimeInForce

NEW_TOOLS = {
    "get_market",
    "place_order",
    "cancel_order",
    "get_orders",
    "get_positions",
    "get_wallet",
    "transfer",
}


def margin_service(db: Database, book: PaperBook) -> MarginService:
    """A margin service on the test book, only for the tool list (no command runs here)."""
    return MarginService(
        SqliteMarginJournal(db),
        book,
        db.transaction,
        default_margin_rules,
        lambda asset: None,
        lambda: 1000,
    )


def text_of(result: CallToolResult) -> str:
    return "\n".join(getattr(block, "text", "") for block in result.content)


async def call(server: FastMCP, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async with create_connected_server_and_client_session(server) as client:
        return await client.call_tool(name, arguments)


def base_tools(path: Path, positions: PositionSource | None = None) -> BacktestTools:
    market = build_market()
    fake = FakeSandbox()
    clock = FakeClock(NOW).__call__
    db = Database(path)
    registry = RunRegistry(store=SqliteRunStore(db))
    guard = GuardService(SqliteGuardStore(db), market, clock)
    return BacktestTools(
        GetGuide("guide", {}, market, guard),
        market,
        ValidateStrategy(market, fake, clock, guard),
        RunBacktest(market, fake, registry, clock, guard),
        registry,
        JobRunner(),
        max_wait_s=600.0,
        strategies=StrategyService(SqliteStrategyStore(db), fake, market, clock),
        guard=guard,
        positions=positions,
    )


class NoTicker:
    async def fetch_ticker(self, symbol: str) -> Any:
        raise RuntimeError("no ticker in this test")

    async def fetch_tickers(self) -> list[Any]:
        return []

    async def fetch_tickers_for(self, symbols: list[str]) -> list[Any]:
        return []

    async def fetch_trades(self, symbol: str, limit: int) -> list[Any]:
        return []


class NoCandles:
    async def fetch_candles(self, symbol: str, timeframe: str, start: int, end: int) -> list[Any]:
        return []


def paper_server(tmp_path: Path) -> tuple[FastMCP, PaperBook]:
    db = Database(tmp_path / "paper.sqlite")
    book, _, _ = make_book(tmp_path / "paper.sqlite", Clock(1000), db=db)
    clock = Clock(1000).__call__
    live = LiveControl(
        book,
        SqliteLiveStore(db),
        FakeSandbox(),
        NoCandles(),  # pyright: ignore[reportArgumentType]
        None,
        FakeClock(NOW).__call__,
        3,
    )
    agents = AgentService(book, SqliteAgentStore(db), NoCandles(), clock, live)  # pyright: ignore[reportArgumentType]
    core = Trading(book, None, agents)
    trading = TradingTools(core, WalletService(book))
    feed = EventFeed(SqliteFeedStore(db), Clock(1000))
    sender = WebhookSender(HttpxNotifier(), feed, SqliteFeedStore(db), Clock(1000))
    alerts = AlertService(SqliteFeedStore(db), feed, book, NoTicker(), Clock(1000), sender)
    server = build_mcp_server(
        base_tools(tmp_path / "db.sqlite"),
        None,
        trading,
        LiveTools(live),
        EventTools(feed, alerts),
        BriefingTools(BriefingService(core, WalletService(book), clock), agents),
        AgentTools(agents),
        replay=ReplayTools(cast(ReplayService, None)),
        margin=MarginTools(margin_service(db, book)),
    )
    return server, book


async def test_twenty_nine_tools_and_no_top_up_or_reset(tmp_path: Path) -> None:
    server, book = paper_server(tmp_path)
    async with create_connected_server_and_client_session(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
    # F24 adds 2; F25 adds 2; F26 A1 adds lists; F26 A2 adds set_position_tpsl; F26 B1 adds 2;
    # F27 adds 8 replay tools; F28 adds 4 margin tools
    assert len(names) == 46
    assert names >= NEW_TOOLS | {"get_briefing", "start_agent", "log_decision"}
    assert {"start_live", "get_live", "stop_live"} <= names
    assert not {n for n in names if "top_up" in n or "reset" in n}
    await book.close()


async def test_place_order_fills_and_reports_the_llm_source(tmp_path: Path) -> None:
    server, book = paper_server(tmp_path)
    await book.ensure_started()
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    result = await call(
        server,
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quote": "50"},
    )
    assert not result.isError
    text = text_of(result)
    assert "FILLED" in text and "[llm]" in text
    assert "now free: 0.4995 BTC; to sell all of it use quantity 0.499" in text
    assert "filled 0.5 @ 100 avg, 1 fill, fee 0.0005 BTC" in text
    orders = (result.structuredContent or {})["orders"]
    assert orders[0]["source"] == "llm"
    assert orders[0]["status"] == "FILLED"
    await book.close()


async def test_resting_limit_shows_the_lock_and_cancel_releases_it(tmp_path: Path) -> None:
    server, book = paper_server(tmp_path)
    await book.ensure_started()
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    placed = await call(
        server,
        "place_order",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "0.1",
            "price": "95",
            "tif": "GTC",
        },
    )
    assert "NEW LIMIT BUY 0.1 BTCUSDT @ 95 (locked 9.5 USDT) [llm]" in text_of(placed)
    cancelled = await call(server, "cancel_order", {"symbol": "BTCUSDT", "order_id": 1})
    assert "released 9.5 USDT" in text_of(cancelled)
    assert book.wallets.spot.balance("USDT").free == Decimal("10000")
    await book.close()


async def test_a_bad_side_is_a_tool_error_with_a_hint(tmp_path: Path) -> None:
    server, book = paper_server(tmp_path)
    result = await call(server, "place_order", {"symbol": "BTCUSDT", "side": "HOLD"})
    assert result.isError
    assert "side must be one of: BUY, SELL" in text_of(result)
    await book.close()


async def test_get_wallet_lists_free_and_locked_with_value(tmp_path: Path) -> None:
    server, book = paper_server(tmp_path)
    result = await call(server, "get_wallet", {"wallet": "spot"})
    text = text_of(result)
    assert text.splitlines()[0] == "spot wallet"
    assert "USDT free 10000 locked 0 (about 10000 USDT)" in text
    await book.close()


async def test_a_restart_gap_shows_in_order_history_and_in_wallet_history(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    first, _, _ = make_book(path, Clock(1000))
    await first.ensure_started()
    await first.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await Trading(first).place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=Decimal("0.1"),
            price=Decimal("95"),
            tif=TimeInForce.GTC,
        )
    )
    await first.close()

    reopened, _, _ = make_book(path, Clock(5000))
    server = FastMCP("restart-test")
    TradingTools(Trading(reopened), WalletService(reopened)).register(server)
    async with create_connected_server_and_client_session(server) as client:
        orders = await client.call_tool("get_orders", {"status": "history"})
        wallet = await client.call_tool("get_wallet", {"wallet": "spot", "history": True})
    assert "matching_paused from 1000 to 5000" in text_of(orders)
    assert "matching_paused spot USDT" in text_of(wallet)
    assert "from 1000 to 5000" in text_of(wallet)
    await reopened.close()
