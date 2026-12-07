"""F17 AC1: every producer writes its event once, in commit order, with the right kind, severity
and source; a failing commit leaves no event behind (the event is in the same transaction)."""

import sqlite3
from decimal import Decimal as D
from pathlib import Path

import pytest

from application.f17_support import read_feed
from application.paper_support import (
    ZERO_FEES,
    Clock,
    QueueStream,
    book_event,
    catalog_for,
    make_book,
)
from application.test_f16_live import (
    FakeCandles,
    at,
    build,
    buy_all_at,
    closed_at,
    request,
)
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.events import EventFeed
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import StreamState
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.book_matcher import BookSettings
from papertrading.domain.live.events import stream_draft
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import Candle, OrderType, Side, TimeInForce

SYMBOL = "BTCUSDT"


def kinds(events: list, source: str) -> list[tuple[str, str, str]]:
    return [(e.kind, e.severity, e.source) for e in events if e.source == source]


async def test_paper_fill_is_one_event_in_order_with_its_message(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    clock = Clock(1_000)
    book, _, _ = make_book(path, clock, fees={SYMBOL: ZERO_FEES})
    trading = Trading(book)
    await book.ensure_started()
    await book.live.handle(book_event(1_000, asks=[("100", "10")], bids=[("99", "10")]))
    await trading.place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("0.5")))
    (resting,) = await trading.place(
        PlaceArgs(
            SYMBOL,
            Side.BUY,
            OrderType.LIMIT,
            quantity=D("1"),
            price=D("50"),
            tif=TimeInForce.GTC,
        )
    )
    await trading.cancel(resting.order_id)
    await book.close()

    events = [e for e in read_feed(path) if e.source == "paper"]
    assert [e.kind for e in events] == ["order_filled", "order_canceled"]
    assert [e.severity for e in events] == ["info", "info"]
    assert events[0].message == f"BUY 0.5 BTCUSDT at 100 (order {events[0].data['order_id']})"
    assert events[0].id < events[1].id


async def test_a_failing_paper_commit_leaves_no_event_and_no_fill(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    clock = Clock(1_000)
    book, _, _ = make_book(path, clock, fees={SYMBOL: ZERO_FEES})
    trading = Trading(book)
    await book.ensure_started()
    await book.live.handle(book_event(1_000, asks=[("100", "10")], bids=[("99", "10")]))
    db = Database(path)
    db.query(
        "CREATE TRIGGER fail_fill BEFORE INSERT ON events WHEN NEW.kind = 'order_filled' "
        "BEGIN SELECT RAISE(ABORT, 'disk full (test)'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        await trading.place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("0.5")))
    assert book.account.fills() == []
    assert [b.free for b in book.balances() if b.asset == "USDT"] == [D("10000")]
    assert read_feed(path) == []

    db.query("DROP TRIGGER fail_fill")
    db.close()
    await trading.place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("0.5")))
    await book.close()
    assert [e.kind for e in read_feed(path)] == ["order_filled"]


async def test_stream_going_stale_and_recovering_are_each_one_event(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    clock = Clock(1_000)
    stream = QueueStream()
    db = Database(path)
    feed = EventFeed(SqliteFeedStore(db), clock)

    def record(status) -> None:  # type: ignore[no-untyped-def]
        feed.record([stream_draft(status.symbol, status.state is StreamState.STALE, status.time)])

    async def catalog():  # type: ignore[no-untyped-def]
        return await catalog_for({SYMBOL: ZERO_FEES})

    book = PaperBook(
        SqliteTradingStore(db),
        lambda: stream,
        catalog,
        clock,
        {"USDT": D("10000")},
        BookSettings(stale_ms=1_000),
        on_stream=record,
    )
    await book.ensure_started()
    await book.live.watch(SYMBOL)
    await book.live.handle(book_event(1_000, asks=[("100", "1")], bids=[("99", "1")]))
    await book.live.tick()
    assert read_feed(path) == []
    clock.now = 4_000
    await book.live.tick()
    await book.live.tick()
    clock.now = 4_100
    await book.live.handle(book_event(4_100, asks=[("100", "1")], bids=[("99", "1")]))
    await book.live.tick()
    await book.close()
    events = read_feed(path)
    assert [(e.kind, e.severity) for e in events] == [
        ("stream_stale", "warning"),
        ("stream_recovered", "info"),
    ]
    assert events[0].message == "BTCUSDT stream stale: no trades or book updates"


async def test_matching_paused_after_a_restart_with_open_orders(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    clock = Clock(1_000)
    book, _, _ = make_book(path, clock, fees={SYMBOL: ZERO_FEES})
    trading = Trading(book)
    await book.ensure_started()
    await book.live.handle(book_event(1_000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(
        PlaceArgs(
            SYMBOL,
            Side.BUY,
            OrderType.LIMIT,
            quantity=D("1"),
            price=D("50"),
            tif=TimeInForce.GTC,
        )
    )
    await book.close()

    later, _, _ = make_book(path, Clock(61_000), fees={SYMBOL: ZERO_FEES})
    await later.ensure_started()
    await later.close()
    paused = [e for e in read_feed(path) if e.kind == "matching_paused"]
    assert len(paused) == 1
    assert (paused[0].severity, paused[0].source) == ("warning", "paper")


async def test_live_start_fill_and_retry_after_a_failed_save_are_each_one_event(
    tmp_path: Path,
) -> None:
    # commit 1 marks the start running; commit 2 is the first candle save and fails
    h = await build(tmp_path, buy_all_at(600), fail_on=2)
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        assert kinds(read_feed(tmp_path / "db.sqlite"), run_id) == [("run_started", "info", run_id)]
        await h.tick(600)
        assert kinds(read_feed(tmp_path / "db.sqlite"), run_id) == [("run_started", "info", run_id)]
        await h.tick(600)
        events = [e for e in read_feed(tmp_path / "db.sqlite") if e.source == run_id]
        assert [(e.kind, e.severity) for e in events] == [
            ("run_started", "info"),
            ("order_filled", "info"),
        ]
        assert events[1].message == f"BUY 1 BTCUSDT at 100 (order {events[1].data['order_id']})"
    finally:
        await h.close()


async def test_risk_stop_is_a_warning_with_the_run_source(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(600), feed=FakeCandles({601: 90.0}))
    try:
        view = await h.control.start(request(stops=RiskStops(stop_loss_pct=D("5"))))
        run_id = view.record.config.run_id
        await h.tick(600)
        await h.tick(601, ask="90.5", bid="90")
        events = [e for e in read_feed(tmp_path / "db.sqlite") if e.source == run_id]
        stops = [e for e in events if e.kind == "risk_stop"]
        assert [(e.severity, e.source) for e in stops] == [("warning", run_id)]
        assert "loss limit" in stops[0].message
    finally:
        await h.close()


async def test_gap_is_a_warning_and_a_failed_strategy_is_critical(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(608))
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        h.clock.now = closed_at(607)
        await h.paper.live.handle(book_event(h.clock.now, [("100", "1000")], [("99.9", "1000")]))
        await h.control.poll_all()
        gaps = [e for e in read_feed(tmp_path / "db.sqlite") if e.kind == "gap"]
        assert [(e.severity, e.source) for e in gaps] == [("warning", run_id)]
    finally:
        await h.close()

    def boom(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        if candle.t == at(601):
            raise DomainError(
                ErrorInfo(
                    code="strategy_error",
                    message="ZeroDivisionError: division by zero",
                    hint="check the divisor",
                    details={"line": "7"},
                )
            )
        return []

    h = await build(tmp_path / "second", boom)
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        await h.tick(600)
        await h.tick(601)
        failed = [e for e in read_feed(tmp_path / "second" / "db.sqlite") if e.kind == "run_failed"]
        assert [(e.severity, e.source) for e in failed] == [("critical", run_id)]
        assert "line 7" in failed[0].message
    finally:
        await h.close()
