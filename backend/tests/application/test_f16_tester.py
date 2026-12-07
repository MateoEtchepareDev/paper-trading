"""F16 tester: money and reservation accounting over the recording, a 3-hour sleep, a crash during
a risk stop, risk-stop edge cases, limits, failures and the get_live output.

Reuses the fake clock, closed-candle source, sandbox and ReplayStream of test_f16_live. Candle i
of FakeCandles opens at at(i); the recording is replayed with its trades turned into one-minute
candles.
"""

import asyncio
import dataclasses
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import pytest
from mcp.types import TextContent

from application.paper_support import ZERO_FEES, Clock, book_event, make_book, trade
from application.test_f16_live import (
    BASE,
    NOW,
    STEP,
    FakeCandles,
    Harness,
    ScriptSandbox,
    at,
    build,
    closed_at,
    no_script,
    request,
    run_wallet,
    spot,
)
from papertrading.adapters.inbound.mcp.live_tools import LiveTools
from papertrading.adapters.outbound.market_data.replay_stream import ReplayStream, read_recording
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.application.live_control import LiveControl, RunView
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import LiveChange, StreamEvent
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.book import PublicTrade
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import (
    Candle,
    Fill,
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
)

D = Decimal
RECORDING = Path(__file__).resolve().parents[1] / "fixtures" / "streams" / "btcusdt_60s.jsonl"
PRIOR = BASE - STEP  # one warm-up candle before the replay, so a run can start at BASE + 2 s
Script = Callable[[Candle, PortfolioView], Sequence[Mapping[str, object]]]


class Crash(BaseException):
    """The process dying: nothing after it runs, not even the cleanup."""


class RecordedCandles(FakeCandles):
    """Closed one-minute candles built from the trades of the replayed recording."""

    def __init__(self, candles: Sequence[Candle]) -> None:
        super().__init__()
        self._candles = list(candles)

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        return [c for c in self._candles if start <= c.t < end]


def replayed(copies: int) -> tuple[list[StreamEvent], list[Candle]]:
    """The recording `copies` times back to back, shifted in time, and its minute candles."""
    recorded = sorted(read_recording(RECORDING), key=lambda e: e.time)
    trades = [e for e in recorded if isinstance(e, PublicTrade)]
    first = trades[0].time // STEP * STEP
    span = trades[-1].time // STEP * STEP - first + STEP
    events: list[StreamEvent] = []
    bars: dict[int, list[float]] = {}
    for k in range(copies):
        for e in recorded:
            t = BASE + (e.time - first) + k * span
            events.append(dataclasses.replace(e, time=t))
            if isinstance(e, PublicTrade):
                minute = t // STEP * STEP
                price, qty = float(e.price), float(e.qty)
                bar = bars.get(minute)
                if bar is None:
                    bars[minute] = [price, price, price, price, qty]
                else:
                    bar[1] = max(bar[1], price)
                    bar[2] = min(bar[2], price)
                    bar[3] = price
                    bar[4] += qty
    first_price = float(trades[0].price)
    candles = [Candle(t=PRIOR, o=first_price, h=first_price, l=first_price, c=first_price, v=0.0)]
    for minute, b in sorted(bars.items()):
        candles.append(Candle(t=minute, o=b[0], h=b[1], l=b[2], c=b[3], v=b[4]))
    return events, candles


async def play(h: Harness, events: Iterable[StreamEvent], next_poll: int) -> int:
    """Feed events through a ReplayStream as the live feed would, polling the candles at each
    close (close + 2 s). Returns the next poll time."""
    async for event in ReplayStream(list(events)).events():
        while next_poll <= event.time:
            h.clock.now = next_poll
            await h.control.poll_all()
            next_poll += STEP
        h.clock.now = max(h.clock.now, event.time)
        await h.paper.live.handle(event)
    return next_poll


def trader(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
    """Stateless: buy with all free quote when flat, sell all base when holding."""
    if view.base_free > 0:
        return [
            {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": str(view.base_free)}
        ]
    return [
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "MARKET",
            "quote_order_qty": str(view.quote_free),
        }
    ]


def flows(fills: Iterable[Fill]) -> dict[str, Decimal]:
    """Net movement per asset of a set of fills (zero fees in these tests)."""
    out = {"USDT": D("0"), "BTC": D("0")}
    for fill in fills:
        sign = 1 if fill.side == Side.BUY else -1
        out["BTC"] += sign * fill.qty
        out["USDT"] -= sign * fill.quote_qty
    return out


async def settle(h: Harness, run_id: str) -> RunView:
    for _ in range(200):
        view = await h.control.view(run_id)
        if view.record.state.status != "running":
            return view
        await asyncio.sleep(0.01)
    return await h.control.view(run_id)


async def _pause(seconds: float) -> None:
    return None


async def reopen(db_dir: Path, clock: Clock, feed: FakeCandles) -> tuple[PaperBook, LiveControl]:
    """A new process on the same database: a new book, store and control."""
    db = Database(db_dir / "db.sqlite")  # one connection for both stores, as in production
    book, _, _ = make_book(
        db_dir / "db.sqlite",
        clock,
        fees={"BTCUSDT": ZERO_FEES},
        initial={"USDT": D("1000")},
        db=db,
    )
    store = SqliteLiveStore(db)
    control = LiveControl(book, store, ScriptSandbox(no_script), feed, None, clock, 3, _pause)
    return book, control


def released(book: PaperBook, run_id: str) -> bool:
    try:
        book.wallets.reserved(run_id)
    except DomainError:
        return True
    return False


def buy_one(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
    return [{"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quote_order_qty": "10"}]


# 1. Money: two runs and manual paper orders over the recording


async def test_money_reconciles_over_the_recording(tmp_path: Path) -> None:
    events, candles = replayed(copies=3)
    h = await build(tmp_path, trader, feed=RecordedCandles(candles), now=BASE + 2_000)
    try:
        a = (await h.control.start(request(code="a", quote=D("100")))).record.config.run_id
        b = (await h.control.start(request(code="b", quote=D("200")))).record.config.run_id
        assert (spot(h, "USDT"), spot(h, "BTC")) == (D("700"), D("0"))
        size = len(events) // 3
        poll = BASE + STEP + 2_000
        poll = await play(h, events[:size], poll)
        assert (spot(h, "USDT"), spot(h, "BTC")) == (D("700"), D("0")), (
            "spot moved while runs traded"
        )

        await h.paper.live.place(
            OrderRequest(
                symbol="BTCUSDT",
                side=Side.BUY,
                type=OrderType.MARKET,
                quote_order_qty=D("50"),
                source=OrderSource.MANUAL,
            )
        )
        poll = await play(h, events[size : 2 * size], poll)
        manual_qty = spot(h, "BTC")
        if manual_qty > 0:
            await h.paper.live.place(
                OrderRequest(
                    symbol="BTCUSDT",
                    side=Side.SELL,
                    type=OrderType.MARKET,
                    quantity=manual_qty,
                    source=OrderSource.MANUAL,
                )
            )
        before_last = (spot(h, "USDT"), spot(h, "BTC"))
        poll = await play(h, events[2 * size :], poll)
        assert (spot(h, "USDT"), spot(h, "BTC")) == before_last, "spot moved with no manual order"

        result_a = await h.control.stop(a, False)
        result_b = await h.control.stop(b, True)
        view_a = await h.control.view(a)
        view_b = await h.control.view(b)
        assert view_a.record.state.status == "stopped" and view_b.record.state.status == "stopped"
        assert view_a.fills and view_b.fills, "both runs must have traded"
        assert set(result_b.released) <= {"USDT"}, "close=true should leave only quote"
        assert result_a.released, "close=false should return the held base"

        # No reservation left.
        assert released(h.paper, a) and released(h.paper, b)
        # Each live:<id> wallet nets to zero after release.
        for run_id in (a, b):
            net: dict[str, Decimal] = {}
            for row in h.paper.ledger(f"live:{run_id}", 100_000, 0):
                net[row.asset] = net.get(row.asset, D("0")) + row.free_delta + row.locked_delta
            assert net and all(v == 0 for v in net.values()), net
        # Conservation: spot after the stops = start + all net fill flows (zero fees).
        totals = flows([*view_a.fills, *view_b.fills, *h.paper.account.fills()])
        assert spot(h, "USDT") == D("1000") + totals["USDT"]
        assert spot(h, "BTC") == totals["BTC"]
    finally:
        await h.close()


# 2. Sleep: a 3-hour jump with no restart


async def test_a_three_hour_jump_replays_180_candles_without_orders(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_one, feed=FakeCandles({780: 120.0}))
    try:
        run_id = (await h.control.start(request())).record.config.run_id
        await h.tick(600)
        assert len(h.control.running_ids) == 1
        assert (await h.control.view(run_id)).fills

        h.clock.now = closed_at(780)  # 180 minutes after candle 600 closed: 601..780 are missed
        await h.control.poll_all()
        view = await h.control.view(run_id)
        assert h.sandbox.stepped[1:] == [at(i) for i in range(601, 781)]
        assert view.record.state.processed == 181
        assert view.record.state.last_candle == at(780)
        assert len(view.fills) == 1, "the gap must not invent orders"
        assert view.open_orders == []
        gaps = [e for e in view.events if e.kind == "gap"]
        assert len(gaps) == 1
        assert f"from {at(600)} to {at(780)}: 180 candles" in gaps[0].detail
        marked = [p for p in view.equity if p.time == at(780)]
        assert marked, "no equity point at the latest candle"
        expect = run_wallet(h, run_id, "USDT") + run_wallet(h, run_id, "BTC") * D("120")
        assert marked[-1].equity == expect

        await h.tick(781)  # normal processing resumes
        view = await h.control.view(run_id)
        assert len(view.fills) == 2
        assert view.record.state.last_candle == at(781)
    finally:
        await h.close()


# 3. Crash during a risk stop


async def test_crash_before_the_stop_commit_ends_fully_stopped_or_stops_on_next_check(
    tmp_path: Path,
) -> None:
    h = await build(tmp_path, buy_one_at_600(), feed=FakeCandles({601: 90.0, 602: 90.0}))
    try:
        run_id = (
            await h.control.start(request(stops=RiskStops(stop_loss_pct=D("5"))))
        ).record.config.run_id
        await h.tick(600)
        original = h.live_store.commit

        def crash_on_stop(change: LiveChange) -> None:
            if change.state.status == "stopped":
                raise Crash()
            original(change)

        h.live_store.commit = crash_on_stop
        with pytest.raises(Crash):
            await h.tick(601, ask="90.5", bid="90")
    finally:
        await h.close()

    book, control = await reopen(tmp_path, h.clock, FakeCandles({601: 90.0, 602: 90.0}))
    try:
        await book.ensure_started()
        await control.recover()
        # The restarted process gets its book from the stream, as it would in production.
        await book.live.handle(book_event(closed_at(602), [("90", "1000")], [("90", "1000")]))
        view = await control.view(run_id)
        if view.record.state.status == "running":
            h.clock.now = closed_at(602)  # the next check
            await control.poll_all()
            view = await control.view(run_id)
        assert view.record.state.status == "stopped", "the run must stop on the next check"
        assert released(book, run_id), "reservation still held by a stopped run"
        assert book.wallets.spot.balance("BTC").free == D("0"), "base not sold, or duplicated"
        assert book.wallets.spot.balance("USDT").free == D("990")
    finally:
        await control.close()
        await book.close()


async def test_failed_stop_save_in_process_does_not_leave_the_run_stuck(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_one_at_600(), feed=FakeCandles({601: 90.0, 602: 90.0}))
    try:
        run_id = (
            await h.control.start(request(stops=RiskStops(stop_loss_pct=D("5"))))
        ).record.config.run_id
        await h.tick(600)
        original = h.live_store.commit
        failing = {"on": True}

        def fail_stop_save(change: LiveChange) -> None:
            if failing["on"] and change.state.status == "stopped":
                raise OSError("disk full (test)")
            original(change)

        h.live_store.commit = fail_stop_save
        await h.tick(601, ask="90.5", bid="90")  # the poll logs the failed save
        failing["on"] = False
        await h.tick(602, ask="90", bid="89.9")  # the next check
        view = await h.control.view(run_id)
        assert view.record.state.status == "stopped"
        assert released(h.paper, run_id)
        assert spot(h, "BTC") == D("0")
        # The second stop sells at the bid it sees (89.9); the first stop never saved.
        assert spot(h, "USDT") == D("989.9")
    finally:
        await h.close()


def buy_one_at_600() -> Script:
    """Buys the whole quote on candle 600 only."""

    def script(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        if candle.t == at(600):
            return [
                {
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "type": "MARKET",
                    "quote_order_qty": str(view.quote_free),
                }
            ]
        return []

    return script


# 4. Risk stop edge cases


@pytest.mark.parametrize("pct", ["0", "-5", "100", "150"])
async def test_stop_loss_outside_0_to_100_is_refused_at_start(tmp_path: Path, pct: str) -> None:
    h = await build(tmp_path)
    try:
        with pytest.raises(DomainError) as refused:
            await h.control.start(request(stops=RiskStops(stop_loss_pct=D(pct))))
        assert refused.value.info.location == "stop_loss_pct"
        assert h.control.running_ids == []
    finally:
        await h.close()


async def test_stop_below_the_price_at_start_is_refused(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_one_at_600())
    try:
        # The price is 100; a stop_below of 101 would fire at once, so start refuses it.
        with pytest.raises(DomainError) as refused:
            await h.control.start(request(stops=RiskStops(stop_below=D("101"))))
        assert refused.value.info.code == "invalid_request"
        assert refused.value.info.location == "stop_below"
        assert "under the current price" in (refused.value.info.hint or "")
        assert h.control.running_ids == []
    finally:
        await h.close()


@pytest.mark.parametrize(
    ("stops", "price", "reason"),
    [
        (RiskStops(stop_below=D("89")), "89", "risk_stop:stop_below"),
        (RiskStops(stop_above=D("111")), "111", "risk_stop:stop_above"),
    ],
)
async def test_a_trade_exactly_at_the_level_stops_the_run(
    tmp_path: Path, stops: RiskStops, price: str, reason: str
) -> None:
    h = await build(tmp_path, buy_one_at_600())
    try:
        run_id = (await h.control.start(request(stops=stops))).record.config.run_id
        await h.tick(600)
        await h.paper.live.handle(trade(h.clock.now, price, "1"))
        view = await settle(h, run_id)
        assert view.record.state.stop_reason == reason
    finally:
        await h.close()


async def test_equity_stop_is_checked_on_a_trade_price_too(tmp_path: Path) -> None:
    # The spec says the risk stops are checked after every candle and on every trade price.
    h = await build(tmp_path, buy_one_at_600())
    try:
        run_id = (
            await h.control.start(request(stops=RiskStops(stop_loss_pct=D("5"))))
        ).record.config.run_id
        await h.tick(600)
        await h.paper.live.handle(book_event(h.clock.now, [("90", "1000")], [("90", "1000")]))
        await h.paper.live.handle(trade(h.clock.now, "90", "1"))
        view = await settle(h, run_id)
        assert view.record.state.stop_reason == "risk_stop:stop_loss"
    finally:
        await h.close()


async def test_loss_and_profit_limits_in_one_candle_pick_one_reason(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_one_at_600(), feed=FakeCandles({601: 90.0}))
    try:
        stops = RiskStops(stop_loss_pct=D("5"), take_profit_pct=D("5"))
        run_id = (await h.control.start(request(stops=stops))).record.config.run_id
        await h.tick(600)
        await h.tick(601, ask="90.5", bid="90")
        view = await h.control.view(run_id)
        assert view.record.state.stop_reason == "risk_stop:stop_loss"
        assert len([e for e in view.events if e.kind == "risk_stop"]) == 1
    finally:
        await h.close()


# 5. Limits


async def test_a_failed_run_does_not_hold_a_slot(tmp_path: Path) -> None:
    def boom(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        raise DomainError(ErrorInfo(code="strategy_error", message="boom", hint="fix it"))

    h = await build(tmp_path, no_script, limit=1, by_code={"bad": boom})
    try:
        await h.control.start(request(code="bad"))
        await h.tick(600)
        good = (await h.control.start(request(code="good"))).record.config.run_id
        assert h.control.running_ids == [good]
    finally:
        await h.close()


async def test_a_start_that_failed_does_not_hold_a_slot(tmp_path: Path) -> None:
    h = await build(tmp_path, no_script, limit=1, fail_on=1)  # the run's first save fails
    try:
        with pytest.raises(OSError):
            await h.control.start(request(code="first"))
        assert h.control.running_ids == []
        view = await h.control.start(request(code="second"))
        assert view.record.state.status == "running"
    finally:
        await h.close()


async def test_stopping_a_run_frees_its_slot_and_the_fourth_is_refused(tmp_path: Path) -> None:
    h = await build(tmp_path, no_script, limit=3)
    try:
        ids = [
            (await h.control.start(request(code=c, quote=D("10")))).record.config.run_id
            for c in ("a", "b", "c")
        ]
        with pytest.raises(DomainError) as refused:
            await h.control.start(request(code="d", quote=D("10")))
        assert refused.value.info.code == "live_limit"
        await h.control.stop(ids[0], False)
        await h.control.start(request(code="d", quote=D("10")))
        with pytest.raises(DomainError) as again:
            await h.control.start(request(code="e", quote=D("10")))
        assert again.value.info.code == "live_limit"
    finally:
        await h.close()


async def test_two_starts_at_once_cannot_pass_the_limit(tmp_path: Path) -> None:
    h = await build(tmp_path, no_script, limit=3)
    try:
        for code in ("a", "b"):
            await h.control.start(request(code=code, quote=D("10")))
        results = await asyncio.gather(
            h.control.start(request(code="c", quote=D("10"))),
            h.control.start(request(code="d", quote=D("10"))),
            return_exceptions=True,
        )
        refused = [r for r in results if isinstance(r, DomainError)]
        assert len(refused) == 1
        assert len(h.control.running_ids) == 3
    finally:
        await h.close()


# 6. Strategy failure and timeout


def failing_on_third(error: DomainError) -> Script:
    calls = {"n": 0}

    def script(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        calls["n"] += 1
        if calls["n"] == 1:
            return [
                {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quote_order_qty": "50"},
                {
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "type": "LIMIT",
                    "quantity": "0.5",
                    "price": "50",
                    "time_in_force": "GTC",
                },
            ]
        if calls["n"] == 3:
            raise error
        return []

    return script


@pytest.mark.parametrize("code", ["strategy_error", "timeout"])
async def test_failure_on_candle_three_stops_alone_and_keeps_the_position(
    tmp_path: Path, code: str
) -> None:
    details = {"line": "7"} if code == "strategy_error" else {}
    error = DomainError(
        ErrorInfo(code=code, message="it went wrong", hint="check the divisor", details=details)
    )
    h = await build(tmp_path, no_script, by_code={"bad": failing_on_third(error)})
    try:
        bad = (await h.control.start(request(code="bad"))).record.config.run_id
        good = (await h.control.start(request(code="good"))).record.config.run_id
        for i in (600, 601, 602):
            await h.tick(i)
        view = await h.control.view(bad)
        state = view.record.state
        assert (state.status, state.stop_reason) == ("failed", code)
        failed = [e for e in view.events if e.kind == "failed"]
        assert failed and "check the divisor" in failed[0].detail
        if code == "strategy_error":
            assert "line 7" in failed[0].detail
        assert view.open_orders == []
        statuses = {o.order_id: o.status for o in state.account.orders}
        assert statuses[2] == OrderStatus.CANCELED, statuses  # the resting limit buy
        assert not [e for e in view.events if e.kind == "sell"], "a failed run must not sell"
        assert released(h.paper, bad)
        assert spot(h, "BTC") == D("0.5"), "the position must be returned, not sold"
        assert spot(h, "USDT") == D("850")  # 1000 - 100 (good) - 50 (bad keeps its 50 spent)
        good_view = await h.control.view(good)
        assert good_view.record.state.status == "running"
        assert good_view.record.state.last_candle == at(602)
    finally:
        await h.close()


# 7. get_live output and APR


async def test_get_live_fits_15_lines_and_1500_chars_with_many_fills(tmp_path: Path) -> None:
    calls = {"n": 0}

    def flip(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        calls["n"] += 1
        side = "BUY" if calls["n"] % 2 else "SELL"
        return [{"symbol": "BTCUSDT", "side": side, "type": "MARKET", "quantity": "0.1"}]

    h = await build(tmp_path, flip)
    try:
        run_id = (await h.control.start(request())).record.config.run_id
        for i in range(600, 651):
            await h.tick(i)
        view = await h.control.view(run_id)
        assert len(view.fills) >= 50
        result = await LiveTools(h.control).get_live(run_id)
        content = result.content[0]
        assert isinstance(content, TextContent)
        text = content.text
        assert len(text.splitlines()) <= 15, len(text.splitlines())
        assert len(text) <= 1500, len(text)
    finally:
        await h.close()


async def test_apr_is_n_a_before_24_hours_and_a_number_after(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_one_at_600(), feed=FakeCandles({601: 110.0}))
    try:
        run_id = (await h.control.start(request())).record.config.run_id
        await h.tick(600)
        await h.tick(601)
        tools = LiveTools(h.control)
        h.clock.now = NOW + 23 * 3_600_000
        early = await tools.get_live(run_id)
        early_text = early.content[0]
        assert isinstance(early_text, TextContent)
        assert "APR n/a (shown after 24 h)" in early_text.text
        h.clock.now = NOW + 25 * 3_600_000
        late = await tools.get_live(run_id)
        late_text = late.content[0]
        assert isinstance(late_text, TextContent)
        match = re.search(r"APR ([+-]?\d+(?:\.\d+)?)%", late_text.text)
        assert match is not None, late_text.text
        assert "APR n/a" not in late_text.text
    finally:
        await h.close()
