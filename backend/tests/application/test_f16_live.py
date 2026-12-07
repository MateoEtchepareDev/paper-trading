"""F16 live runs with fake candles, a fake clock, a scripted strategy session and the F14 stream
fake. Book and trade events are handed to the matcher directly, so nothing waits on a socket.

Candle i of the test feed opens at BASE + i * STEP. A run started at NOW processes the candles
from index 600 on. `tick(i)` moves the clock to the poll for candle i (its close plus two seconds),
sends a fresh book at that time, and polls every feed once.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest

from application.paper_support import ZERO_FEES, Clock, book_event, make_book, trade
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.application.live_control import LiveControl, RunView, StartRequest
from papertrading.application.live_runner import LiveRun
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import LiveChange
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import Candle

D = Decimal
STEP = 60_000
BASE = (1_700_000_000_000 // STEP) * STEP
NOW = BASE + 600 * STEP + 5_000
CANDLES = 800
Script = Callable[[Candle, PortfolioView], Sequence[Mapping[str, object]]]


def at(index: int) -> int:
    return BASE + index * STEP


def closed_at(index: int) -> int:
    """The clock time at which candle `index` has closed and its poll runs."""
    return at(index + 1) + 2_000


class FakeCandles:
    """Serves the candles in [start, end). `prices` overrides the close of some candles."""

    def __init__(self, prices: Mapping[int, float] | None = None) -> None:
        self.prices = dict(prices or {})
        self.shuffle = False

    def candle(self, index: int) -> Candle:
        close = self.prices.get(index, 100.0)
        return Candle(t=at(index), o=close, h=close + 0.5, l=close - 0.5, c=close, v=1.0)

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        found = [self.candle(i) for i in range(CANDLES) if start <= at(i) < end]
        if self.shuffle:
            found = list(reversed(found)) + found[:2]
        return found


class ScriptSession:
    def __init__(self, script: Script, owner: "ScriptSandbox") -> None:
        self.params: Mapping[str, object] = {}
        self.warmup = 0
        self._script = script
        self._owner = owner

    async def step(
        self, candle: Candle, view: PortfolioView
    ) -> tuple[list[dict[str, object]], list[str]]:
        self._owner.stepped.append(candle.t)
        return [dict(i) for i in self._script(candle, view)], []

    async def close(self) -> None:
        return None


class ScriptSandbox:
    """Runs the script for the code it is given (by_code), or the default script."""

    def __init__(self, script: Script, by_code: Mapping[str, Script] | None = None) -> None:
        self._script = script
        self._by_code = dict(by_code or {})
        self.stepped: list[int] = []

    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: object,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> ScriptSession:
        return ScriptSession(self._by_code.get(code, self._script), self)


class FailingLiveStore(SqliteLiveStore):
    """The live store; the commit with number `fail_on` (1-based) raises instead."""

    def __init__(self, db: Database, fail_on: int | None = None) -> None:
        super().__init__(db)
        self.fail_on = fail_on
        self.commits = 0

    def commit(self, change: LiveChange) -> None:
        self.commits += 1
        if self.commits == self.fail_on:
            raise OSError("disk full (test)")
        super().commit(change)


@dataclass
class Harness:
    clock: Clock
    paper: PaperBook
    control: LiveControl
    sandbox: ScriptSandbox
    feed: FakeCandles
    live_store: FailingLiveStore

    async def close(self) -> None:
        await self.control.close()
        await self.paper.close()

    async def tick(self, index: int, ask: str = "100", bid: str = "99.9") -> None:
        self.clock.now = closed_at(index)
        await self.paper.live.handle(book_event(self.clock.now, [(ask, "1000")], [(bid, "1000")]))
        await self.control.poll_all()


async def _no_sleep(seconds: float) -> None:
    return None


def no_script(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
    return []


def buy_all_at(index: int) -> Script:
    def script(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        if candle.t == at(index):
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


async def build(
    db_dir: Path,
    script: Script = no_script,
    fail_on: int | None = None,
    limit: int = 3,
    now: int = NOW,
    feed: FakeCandles | None = None,
    by_code: Mapping[str, Script] | None = None,
) -> Harness:
    clock = Clock(now)
    fake_feed = feed or FakeCandles()
    db = Database(db_dir / "db.sqlite")  # one connection: the paper book and the runs share it
    book, _, _ = make_book(
        db_dir / "db.sqlite",
        clock,
        fees={"BTCUSDT": ZERO_FEES},
        initial={"USDT": D("1000")},
        db=db,
    )
    sandbox = ScriptSandbox(script, by_code)
    live_store = FailingLiveStore(db, fail_on)
    control = LiveControl(book, live_store, sandbox, fake_feed, None, clock, limit, _no_sleep)
    return Harness(clock, book, control, sandbox, fake_feed, live_store)


def request(**overrides: object) -> StartRequest:
    values: dict[str, object] = {
        "symbol": "BTCUSDT",
        "timeframe": "1m",
        "quote": D("100"),
        "code": "def on_candle(ctx):\n    pass\n",
        "stops": RiskStops(),
    }
    values.update(overrides)
    return StartRequest(**values)  # pyright: ignore[reportArgumentType]


def spot(h: Harness, asset: str) -> Decimal:
    return h.paper.wallets.spot.balance(asset).free


def run_wallet(h: Harness, run_id: str, asset: str) -> Decimal:
    return h.paper.wallets.reserved(run_id).balance(asset).free


def released_run(h: Harness, run_id: str) -> None:
    with pytest.raises(DomainError):
        h.paper.wallets.reserved(run_id)


async def test_start_reserves_quote_and_the_order_fills_in_the_run_wallet(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(600))
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        assert spot(h, "USDT") == D("900")
        assert run_wallet(h, run_id, "USDT") == D("100")
        await h.tick(600)
        view = await h.control.view(run_id)
        assert [f.qty for f in view.fills] == [D("1")]
        assert run_wallet(h, run_id, "USDT") == D("0")
        assert run_wallet(h, run_id, "BTC") == D("1")
        assert spot(h, "USDT") == D("900")
        assert spot(h, "BTC") == D("0")
        assert view.record.state.processed == 1
        ledger = h.paper.ledger(None, 100, 0)
        usdt = sum((r.free_delta + r.locked_delta for r in ledger if r.asset == "USDT"), D("0"))
        assert usdt == D("900")
        assert {r.wallet for r in ledger} == {"spot", f"live:{run_id}"}
    finally:
        await h.close()


async def test_each_candle_is_processed_once_even_if_delivered_twice_or_out_of_order(
    tmp_path: Path,
) -> None:
    h = await build(tmp_path, buy_all_at(600))
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        h.feed.shuffle = True
        await h.tick(600)
        await h.tick(600)
        assert h.sandbox.stepped == [at(600)]
        record = h.live_store.load(run_id)
        assert record is not None
        assert record.state.last_candle == at(600)
    finally:
        await h.close()


async def test_failed_save_leaves_the_candle_unprocessed_and_the_retry_processes_it_once(
    tmp_path: Path,
) -> None:
    # commit 1 marks the start running; commit 2 is the first candle save
    h = await build(tmp_path, buy_all_at(600), fail_on=2)
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        await h.tick(600)
        record = h.live_store.load(run_id)
        assert record is not None
        assert record.state.last_candle == at(599)
        assert record.state.account.fills == []
        assert run_wallet(h, run_id, "USDT") == D("100")
        await h.tick(600)
        view = await h.control.view(run_id)
        assert view.record.state.last_candle == at(600)
        assert len(view.fills) == 1
        assert run_wallet(h, run_id, "BTC") == D("1")
        assert h.sandbox.stepped == [at(600), at(600)]
    finally:
        await h.close()


async def test_gap_is_replayed_without_orders_and_recorded(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(608))
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        h.clock.now = closed_at(607)
        await h.paper.live.handle(book_event(h.clock.now, [("100", "1000")], [("99.9", "1000")]))
        await h.control.poll_all()
        view = await h.control.view(run_id)
        assert view.record.state.last_candle == at(607)
        assert view.record.state.processed == 8
        assert view.open_orders == []
        assert view.fills == []
        gaps = [e for e in view.events if e.kind == "gap"]
        assert len(gaps) == 1
        assert "8 candles" in gaps[0].detail
        await h.tick(608)
        view = await h.control.view(run_id)
        assert len(view.fills) == 1
        assert view.record.state.last_candle == at(608)
    finally:
        await h.close()


async def test_restart_reattaches_the_run_and_replays_missed_candles(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(602))
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        await h.tick(600)
    finally:
        await h.close()
    h2 = await build(tmp_path, buy_all_at(602), now=closed_at(607))
    try:
        assert await h2.control.recover() == [run_id]
        await h2.control.poll_all()
        view = await h2.control.view(run_id)
        assert view.record.state.last_candle == at(607)
        assert view.fills == []
        assert [e.kind for e in view.events].count("gap") == 1
        await h2.tick(608)
        assert h2.sandbox.stepped[-1] == at(608)
        view = await h2.control.view(run_id)
        assert view.record.state.last_candle == at(608)
    finally:
        await h2.close()


async def test_stop_loss_stops_the_run_sells_and_returns_the_funds(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(600), feed=FakeCandles({601: 90.0}))
    try:
        view = await h.control.start(request(stops=RiskStops(stop_loss_pct=D("5"))))
        run_id = view.record.config.run_id
        await h.tick(600)
        await h.tick(601, ask="90.5", bid="90")
        view = await h.control.view(run_id)
        assert view.record.state.status == "stopped"
        assert view.record.state.stop_reason == "risk_stop:stop_loss"
        assert any(e.kind == "risk_stop" for e in view.events)
        assert spot(h, "BTC") == D("0")
        assert spot(h, "USDT") == D("990")
        released_run(h, run_id)
    finally:
        await h.close()


async def test_take_profit_stops_the_run(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(600), feed=FakeCandles({601: 106.0}))
    try:
        view = await h.control.start(request(stops=RiskStops(take_profit_pct=D("5"))))
        run_id = view.record.config.run_id
        await h.tick(600)
        await h.tick(601, ask="106", bid="106")
        view = await h.control.view(run_id)
        assert view.record.state.stop_reason == "risk_stop:take_profit"
        assert spot(h, "USDT") == D("1006")
    finally:
        await h.close()


async def _settle(h: Harness, run_id: str) -> RunView:
    for _ in range(200):
        view = await h.control.view(run_id)
        if view.record.state.status != "running":
            return view
        await asyncio.sleep(0.01)
    return await h.control.view(run_id)


async def test_price_below_level_stops_the_run_on_a_trade(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(600))
    try:
        view = await h.control.start(request(stops=RiskStops(stop_below=D("89"))))
        run_id = view.record.config.run_id
        await h.tick(600)
        await h.paper.live.handle(book_event(h.clock.now, [("88", "1000")], [("88", "1000")]))
        await h.paper.live.handle(trade(h.clock.now, "88", "1"))
        view = await _settle(h, run_id)
        assert view.record.state.stop_reason == "risk_stop:stop_below"
        assert spot(h, "BTC") == D("0")
    finally:
        await h.close()


async def test_price_above_level_stops_the_run_on_a_trade(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(600))
    try:
        view = await h.control.start(request(stops=RiskStops(stop_above=D("111"))))
        run_id = view.record.config.run_id
        await h.tick(600)
        await h.paper.live.handle(book_event(h.clock.now, [("112", "1000")], [("111.5", "1000")]))
        await h.paper.live.handle(trade(h.clock.now, "112", "1"))
        view = await _settle(h, run_id)
        assert view.record.state.stop_reason == "risk_stop:stop_above"
    finally:
        await h.close()


async def test_fourth_run_is_refused_with_live_limit(tmp_path: Path) -> None:
    h = await build(tmp_path, no_script, limit=3)
    try:
        for code in ("a", "b", "c"):
            await h.control.start(request(code=code, quote=D("10")))
        with pytest.raises(DomainError) as refused:
            await h.control.start(request(code="d", quote=D("10")))
        assert refused.value.info.code == "live_limit"
        assert refused.value.info.hint is not None
        assert len(h.control.running_ids) == 3
    finally:
        await h.close()


async def test_failing_strategy_fails_alone_with_line_and_hint(tmp_path: Path) -> None:
    calls = {"n": 0}

    def fail_at_third(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        calls["n"] += 1
        if calls["n"] == 3:
            raise DomainError(
                ErrorInfo(
                    code="strategy_error",
                    message="ZeroDivisionError: division by zero",
                    hint="check the divisor",
                    details={"line": "7"},
                )
            )
        if calls["n"] == 1:
            return [
                {
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "type": "LIMIT",
                    "quantity": "0.5",
                    "price": "50",
                    "time_in_force": "GTC",
                }
            ]
        return []

    h = await build(tmp_path, no_script, by_code={"bad": fail_at_third})
    try:
        bad = await h.control.start(request(code="bad"))
        good = await h.control.start(request(code="good"))
        bad_id = bad.record.config.run_id
        good_id = good.record.config.run_id
        await h.tick(600)
        await h.tick(601)
        await h.tick(602)
        bad_view = await h.control.view(bad_id)
        assert bad_view.record.state.status == "failed"
        assert bad_view.record.state.stop_reason == "strategy_error"
        assert bad_view.record.state.error is not None
        assert bad_view.record.state.error.hint == "check the divisor"
        assert any(e.kind == "failed" and "line 7" in e.detail for e in bad_view.events)
        assert bad_view.open_orders == []
        assert str(bad_view.record.state.account.orders[0].status) == "CANCELED"
        released_run(h, bad_id)
        assert spot(h, "USDT") == D("1000") - D("100")
        good_view = await h.control.view(good_id)
        assert good_view.record.state.status == "running"
        assert good_view.record.state.last_candle == at(602)
    finally:
        await h.close()


async def test_stop_without_close_keeps_the_base_and_with_close_sells_it(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(600))
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        await h.tick(600, ask="100", bid="100")
        result = await h.control.stop(run_id, False)
        assert result.view.record.state.status == "stopped"
        assert result.released == {"BTC": D("1")}
        assert spot(h, "BTC") == D("1")
        assert spot(h, "USDT") == D("900")
    finally:
        await h.close()
    second = tmp_path / "second"
    second.mkdir()
    h = await build(second, buy_all_at(600))
    try:
        view = await h.control.start(request())
        run_id = view.record.config.run_id
        await h.tick(600, ask="100", bid="100")
        result = await h.control.stop(run_id, True)
        assert result.view.record.state.status == "stopped"
        assert spot(h, "BTC") == D("0")
        assert spot(h, "USDT") == D("1000")
    finally:
        await h.close()


async def test_two_runs_and_the_paper_account_see_the_same_book_events(tmp_path: Path) -> None:
    h = await build(tmp_path, buy_all_at(600))
    try:
        first = await h.control.start(request(code="a", quote=D("100")))
        second = await h.control.start(request(code="b", quote=D("50")))
        await h.tick(600)
        a = await h.control.view(first.record.config.run_id)
        b = await h.control.view(second.record.config.run_id)
        assert [f.qty for f in a.fills] == [D("1")]
        assert [f.qty for f in b.fills] == [D("0.5")]
        assert spot(h, "USDT") == D("850")
        assert spot(h, "BTC") == D("0")
        assert h.paper.account.open_orders() == []
    finally:
        await h.close()


class Crash(BaseException):
    """Stands in for the process dying: nothing after it runs, not even the cleanup."""


async def restart(db_dir: Path, clock: Clock) -> tuple[PaperBook, LiveControl, SqliteLiveStore]:
    db = Database(db_dir / "db.sqlite")  # one connection for both stores, as in production
    book, _, _ = make_book(
        db_dir / "db.sqlite",
        clock,
        fees={"BTCUSDT": ZERO_FEES},
        initial={"USDT": D("1000")},
        db=db,
    )
    store = SqliteLiveStore(db)
    control = LiveControl(
        book, store, ScriptSandbox(no_script), FakeCandles(), None, clock, 3, _no_sleep
    )
    return book, control, store


def reserve_sums(book: PaperBook, run_id: str) -> dict[str, Decimal]:
    """Free amounts moved into and out of the run's wallet, by kind (reserve, release)."""
    out: dict[str, Decimal] = {}
    for row in book.ledger(f"live:{run_id}", 100, 0):
        out[row.kind] = out.get(row.kind, D("0")) + row.free_delta
    return out


async def test_crash_inside_the_start_leaves_nothing_reserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = await build(tmp_path)

    def die(self: LiveRun) -> None:
        raise Crash()

    monkeypatch.setattr(LiveRun, "start_change", die)
    with pytest.raises(Crash):
        await h.control.start(request())
    run_id = h.live_store.starting()[0].config.run_id
    book, control, store = await restart(tmp_path, h.clock)
    await book.ensure_started()
    # The reserve and the running mark are one transaction, so the crash rolled both back.
    assert book.wallets.spot.balance("USDT").free == D("1000")
    assert reserve_sums(book, run_id) == {}
    assert await control.recover() == []
    assert book.wallets.spot.balance("USDT").free == D("1000")
    record = store.load(run_id)
    assert record is not None
    assert (record.state.status, record.state.stop_reason) == ("failed", "interrupted_start")
    assert [e.kind for e in store.events(run_id)] == ["failed"]
    await control.close()
    await book.close()


async def test_crash_before_the_reserve_leaves_spot_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = await build(tmp_path)
    original = PaperBook.write

    def die_on_reserve(
        self: PaperBook,
        kind: str,
        mutate: Callable[[], None],
        also: Callable[[], None] | None = None,
    ) -> None:
        if kind == "reserve":
            raise Crash()
        original(self, kind, mutate, also)

    monkeypatch.setattr(PaperBook, "write", die_on_reserve)
    with pytest.raises(Crash):
        await h.control.start(request())
    run_id = h.live_store.starting()[0].config.run_id
    book, control, store = await restart(tmp_path, h.clock)
    await control.recover()
    assert book.wallets.spot.balance("USDT").free == D("1000")
    record = store.load(run_id)
    assert record is not None and record.state.status == "failed"
    assert reserve_sums(book, run_id) == {}
    await control.close()
    await book.close()


async def test_a_failed_run_commit_settles_the_start_in_process(tmp_path: Path) -> None:
    h = await build(tmp_path, fail_on=1)  # commit 1 is the start marking the run running
    with pytest.raises(OSError):
        await h.control.start(request())
    run_id = h.live_store.runs(10)[0].config.run_id
    assert h.paper.wallets.spot.balance("USDT").free == D("1000")
    record = h.live_store.load(run_id)
    assert record is not None
    assert (record.state.status, record.state.stop_reason) == ("failed", "start_failed")
    # The reserve rolled back with the failed running mark: nothing was ever held.
    assert reserve_sums(h.paper, run_id) == {}
    assert h.paper.wallets.spot.balance("USDT").free == D("1000")
    await h.close()


async def test_a_running_run_with_no_reservation_is_stopped_as_recovered(tmp_path: Path) -> None:
    h = await build(tmp_path)
    run_id = (await h.control.start(request())).record.config.run_id
    with Database(tmp_path / "db.sqlite").transaction() as conn:
        conn.execute("DELETE FROM ledger WHERE wallet = ?", (f"live:{run_id}",))
    book, control, store = await restart(tmp_path, h.clock)
    await book.ensure_started()
    assert await control.recover() == []
    record = store.load(run_id)
    assert record is not None
    assert (record.state.status, record.state.stop_reason) == ("stopped", "recovered")
    assert [e.kind for e in store.events(run_id)] == ["stopped"]
    await control.close()
    await book.close()
    await h.close()


async def test_a_stopped_run_still_holding_funds_gets_them_back(tmp_path: Path) -> None:
    h = await build(tmp_path)
    run_id = (await h.control.start(request())).record.config.run_id
    await h.control.stop(run_id, False)
    with Database(tmp_path / "db.sqlite").transaction() as conn:
        conn.execute(
            "INSERT INTO ledger (time, wallet, kind, asset, free_delta, locked_delta, note) "
            "VALUES (?, ?, 'reserve', 'USDT', '50', '0', 'left over')",
            (NOW, f"live:{run_id}"),
        )
    book, control, store = await restart(tmp_path, h.clock)
    await book.ensure_started()
    await control.recover()
    assert book.wallets.spot.balance("USDT").free == D("1050")
    record = store.load(run_id)
    assert record is not None and record.state.status == "stopped"
    assert [e.kind for e in store.events(run_id)] == ["stopped", "released"]
    await control.close()
    await book.close()
    await h.close()
