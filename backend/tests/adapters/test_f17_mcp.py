"""F17 MCP: get_events and set_alerts (the tool count is 22), the output shape the LLM reads, and
the rule that no MCP tool can set the webhook (AC5). Output is checked against the spec format."""

import re
from pathlib import Path
from typing import Any, cast

from adapters.test_f15_mcp import base_tools, call, text_of
from application.paper_support import Clock, make_book
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from papertrading.adapters.inbound.mcp.agent_tools import AgentTools, BriefingTools
from papertrading.adapters.inbound.mcp.event_tools import EventTools
from papertrading.adapters.inbound.mcp.live_tools import LiveTools
from papertrading.adapters.inbound.mcp.margin_tools import MarginTools
from papertrading.adapters.inbound.mcp.replay_tools import ReplayTools
from papertrading.adapters.inbound.mcp.server import build_mcp_server
from papertrading.adapters.inbound.mcp.trading_tools import TradingTools
from papertrading.adapters.outbound.notify.webhook import HttpxNotifier
from papertrading.adapters.outbound.storage.agent_store import SqliteAgentStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.agents import AgentService
from papertrading.application.alerts import AlertService, WebhookSender
from papertrading.application.briefing import BriefingService
from papertrading.application.events import EventFeed
from papertrading.application.live_control import LiveControl
from papertrading.application.margin import MarginService
from papertrading.application.paper_book import PaperBook
from papertrading.application.replay import ReplayService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.live.events import DEFAULT_NOTIFY_KINDS, EventKind, draft

NOW = 1_000_000
LINE = re.compile(r"^#(\d+) (\d\d:\d\d:\d\d) (\w+) (\w+) (\S+): (.+)$")


class NoTicker:
    async def fetch_ticker(self, symbol: str) -> Any:
        raise RuntimeError("no ticker in this test")

    async def fetch_tickers(self) -> list[Any]:
        return []

    async def fetch_trades(self, symbol: str, limit: int) -> list[Any]:
        return []


class NoCandles:
    async def fetch_candles(self, symbol: str, timeframe: str, start: int, end: int) -> list[Any]:
        return []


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


def full_server(tmp_path: Path) -> tuple[FastMCP, EventFeed, AlertService]:
    db = Database(tmp_path / "paper.sqlite")
    clock = Clock(NOW)
    book, _, _ = make_book(tmp_path / "paper.sqlite", clock, db=db)
    live = LiveControl(
        book,
        SqliteLiveStore(db),
        _NoSandbox(),  # pyright: ignore[reportArgumentType]
        NoCandles(),  # pyright: ignore[reportArgumentType]
        None,
        clock,
        3,
    )
    agents = AgentService(book, SqliteAgentStore(db), NoCandles(), clock, live)  # pyright: ignore[reportArgumentType]
    core = Trading(book, None, agents)
    trading = TradingTools(core, WalletService(book))
    feed = EventFeed(SqliteFeedStore(db), clock)
    sender = WebhookSender(HttpxNotifier(), feed, SqliteFeedStore(db), clock)
    alerts = AlertService(SqliteFeedStore(db), feed, book, NoTicker(), clock, sender)  # pyright: ignore[reportArgumentType]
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
    return server, feed, alerts


class _NoSandbox:
    async def open(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no strategies in this test")


def _risk(message: str, source: str = "L-1a2b3c4d") -> Any:
    return draft(EventKind.RISK_STOP, NOW + 301_000, source, message)


async def test_twenty_nine_tools_and_none_of_them_sets_the_webhook(tmp_path: Path) -> None:
    server, _, _ = full_server(tmp_path)
    async with create_connected_server_and_client_session(server) as client:
        names = {tool.name for tool in (await client.list_tools()).tools}
    # F24 +2 (symbols, candles); F25 +2; F26 +2 (lists, TP/SL); B1 +2; F27 +8 (replay); F28 +4
    assert len(names) == 46
    assert "place_order_list" in names
    assert {"get_events", "set_alerts"} <= names
    assert not {n for n in names if "webhook" in n or "setting" in n}


async def test_get_events_lines_follow_the_spec_format_and_show_the_next_cursor(
    tmp_path: Path,
) -> None:
    server, feed, _ = full_server(tmp_path)
    feed.record(
        [
            _risk("loss 5% hit at equity 94.8 USDT, base sold"),
            draft(EventKind.GAP, NOW + 302_000, "L-1a2b3c4d", "from 600 to 608: 8 candles"),
            draft(EventKind.ORDER_FILLED, NOW + 303_000, "paper", "BUY 1 BTCUSDT at 100"),
        ]
    )
    result = await call(server, "get_events", {"since_id": 0, "limit": 2})
    lines = text_of(result).splitlines()
    assert len(lines) == 3
    match = LINE.match(lines[0])
    assert match is not None, lines[0]
    assert match.group(3) == "warning" and match.group(4) == "risk_stop"
    assert match.group(5) == "L-1a2b3c4d"
    assert match.group(6) == "loss 5% hit at equity 94.8 USDT, base sold"
    assert lines[-1] == "next since_id=2"
    assert result.structuredContent is not None
    assert len(result.structuredContent["events"]) == 2


async def test_get_events_pages_with_since_id_and_filters_and_refuses_bad_kinds(
    tmp_path: Path,
) -> None:
    server, feed, _ = full_server(tmp_path)
    feed.record([_risk(f"stop {i}") for i in range(4)])
    first = await call(server, "get_events", {"limit": 2})
    assert "next since_id=4" in text_of(first)
    later = await call(server, "get_events", {"since_id": 2, "limit": 10})
    assert [line.split()[0] for line in text_of(later).splitlines()[:-1]] == ["#3", "#4"]
    none = await call(server, "get_events", {"since_id": 4, "kinds": "gap"})
    assert text_of(none) == "no events; next since_id=4"
    bad = await call(server, "get_events", {"kinds": "fills"})
    assert "use kinds from" in text_of(bad)


async def test_set_alerts_add_list_notify_and_remove(tmp_path: Path) -> None:
    server, _, _ = full_server(tmp_path)
    added = await call(
        server,
        "set_alerts",
        {"action": "add", "symbol": "btcusdt", "condition": "price_above", "value": "70000"},
    )
    text = text_of(added)
    match = re.match(r"alert (A-[0-9a-f]{8}) BTCUSDT price_above 70000 once is active", text)
    assert match is not None, text
    listed = text_of(await call(server, "set_alerts", {"action": "list"}))
    assert match.group(1) in listed
    assert (
        listed.splitlines()[-1]
        == f"notify {', '.join(sorted(DEFAULT_NOTIFY_KINDS))} at info or above; webhook: none"
    )
    notify = await call(
        server,
        "set_alerts",
        {"action": "notify", "kinds": "risk_stop,run_failed", "min_severity": "warning"},
    )
    assert text_of(notify) == "notify risk_stop, run_failed at warning or above; webhook: none"
    removed = await call(server, "set_alerts", {"action": "remove", "alert_id": match.group(1)})
    assert text_of(removed) == f"alert {match.group(1)} removed"
    empty = text_of(await call(server, "set_alerts", {"action": "list"}))
    assert empty.startswith("no alerts; add one with action=add")


async def test_the_webhook_shows_as_its_host_only(tmp_path: Path) -> None:
    server, _, alerts = full_server(tmp_path)
    alerts.set_webhook("https://hooks.example.com/services/SECRET-PATH")
    listed = text_of(await call(server, "set_alerts", {"action": "list"}))
    assert listed.endswith("webhook: set (hooks.example.com)")
    assert "SECRET" not in listed


async def test_bad_alert_input_is_a_tool_error_with_a_hint(tmp_path: Path) -> None:
    server, _, _ = full_server(tmp_path)
    bad_action = await call(server, "set_alerts", {"action": "webhook"})
    assert "use one of" in text_of(bad_action)
    bad_value = await call(
        server,
        "set_alerts",
        {"action": "add", "symbol": "BTCUSDT", "condition": "price_above", "value": "0"},
    )
    assert "above 0" in text_of(bad_value) or "value" in text_of(bad_value)
    missing = await call(server, "set_alerts", {"action": "remove", "alert_id": "A-nope"})
    assert "No alert A-nope" in text_of(missing)
