"""F31 tester: money reconciliation with a live run and manual trades, crashes during stop,
log_decision and a refusal journal write, the pause/resume matrix, the limit boundaries through
MCP, wake-ups, and the session briefing. Built on f31_support; the live run reuses F16's request."""

import hashlib
from decimal import Decimal
from pathlib import Path

import pytest
from adapters.test_f15_mcp import call, text_of
from adapters.test_f31_mcp import server_for

from application.f31_support import (
    BASE,
    NOW,
    STEP,
    SYMBOL,
    FailingAgentStore,
    FakeCandles,
    Harness,
    _no_sleep,
    build,
    index_at,
    request,
)
from application.paper_support import ZERO_FEES, Clock, book_event, make_book
from application.test_f16_live import ScriptSandbox, no_script
from application.test_f16_live import request as live_request
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.application.agents import AgentService
from papertrading.application.briefing import BriefingService
from papertrading.application.live_control import LiveControl
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.agent.briefing import budget_chars
from papertrading.domain.agent.journal import DecisionInput, check_decision
from papertrading.domain.agent.session import PauseReason, may_resume
from papertrading.domain.errors import DomainError
from papertrading.domain.models import OrderRequest, OrderType, Side, TimeInForce

D = Decimal
MINUTE = 60_000
HOUR = 3_600_000
DAY = 86_400_000


class Crash(BaseException):
    """The process dying: nothing after it runs, not even the cleanup."""


def buy(quantity: str) -> OrderRequest:
    return OrderRequest(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D(quantity))


def decision(action: str = "hold", reasoning: str = "a reason") -> DecisionInput:
    return check_decision(action, reasoning, None, None, None, None, None)


async def book(h: Harness, ask: str = "100", bid: str = "99.9") -> None:
    await h.paper.live.handle(book_event(h.clock.now, [(ask, "1000")], [(bid, "1000")]))


async def restart(tmp_path: Path, h: Harness) -> Harness:
    """A new process on the same database: the old objects are abandoned, not closed."""
    fresh = await build(tmp_path, now=h.clock.now)
    await fresh.agents.recover()
    await book(fresh)
    return fresh


def wakes(h: Harness) -> list[object]:
    return [e for e in h.feed() if e.kind == "agent_wake"]


def ledger_nets(h: Harness) -> dict[str, dict[str, Decimal]]:
    nets: dict[str, dict[str, Decimal]] = {}
    for row in h.paper.ledger(None, 100_000, 0):
        per = nets.setdefault(row.wallet, {})
        per[row.asset] = per.get(row.asset, D(0)) + row.free_delta + row.locked_delta
    return nets


# 1. Money: two sessions, a live run and manual trades on the same symbol


async def build_live(tmp_path: Path) -> Harness:
    """The f31 harness, but its live control can run a strategy (here one that never trades)."""
    clock = Clock(NOW)
    db = Database(tmp_path / "db.sqlite")
    book_, _, _ = make_book(
        tmp_path / "db.sqlite",
        clock,
        fees={SYMBOL: ZERO_FEES},
        initial={"USDT": D("1000")},
        db=db,
    )
    candles = FakeCandles()
    live = LiveControl(
        book_,
        SqliteLiveStore(db),
        ScriptSandbox(no_script),  # pyright: ignore[reportArgumentType]
        candles,  # pyright: ignore[reportArgumentType]
        None,
        clock,
        3,
        _no_sleep,
    )
    store = FailingAgentStore(db, None)
    agents = AgentService(book_, store, candles, clock, live, _no_sleep)  # pyright: ignore[reportArgumentType]
    return Harness(clock, db, book_, agents, candles, store, live)


async def test_money_two_sessions_live_run_and_manual_trades_reconcile(tmp_path: Path) -> None:
    h = await build_live(tmp_path)
    try:
        a = (await h.agents.start(request("200"))).record.config.agent_id
        b = (await h.agents.start(request("100"))).record.config.agent_id
        run = await h.live.start(live_request(quote=D("100")))
        run_id = run.record.config.run_id
        await h.tick(600)
        before = (h.spot("USDT"), h.spot("BTC"))
        assert before == (D("600"), D("0"))
        await h.agents.place(a, buy("0.5"))
        await h.agents.place(b, buy("0.3"))
        assert (h.spot("USDT"), h.spot("BTC")) == before, "an agent order moved spot"
        await Trading(h.paper).place(PlaceArgs(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("1")))
        assert h.spot("BTC") == D("1")
        assert h.spot("USDT") == D("500")
        await h.agents.stop(a, close=True)
        await h.agents.stop(b, close=True)
        await h.live.stop(run_id, close=True)
        # a: 200 - 50 + 49.95 (bid 99.9); b: 100 - 30 + 29.97; live: 100 back unchanged.
        assert h.spot("USDT") == D("899.92")
        assert h.spot("BTC") == D("1"), "agent base left in spot or double counted"
        assert f"agent:{a}" not in h.paper.wallets.sub_wallets()
        assert f"agent:{b}" not in h.paper.wallets.sub_wallets()
        nets = ledger_nets(h)
        for wallet in (f"agent:{a}", f"agent:{b}", f"live:{run_id}"):
            assert wallet in nets, f"no ledger rows for {wallet}"
            assert all(v == D(0) for v in nets[wallet].values()), (wallet, nets[wallet])
    finally:
        await h.close()


# 2. Crashes during stop-with-close, log_decision and a refusal journal write


async def test_crash_during_stop_with_close_is_never_half(tmp_path: Path) -> None:
    h = await build(tmp_path)
    aid = (await h.agents.start(request("200"))).record.config.agent_id
    await h.tick(600)
    await h.agents.place(aid, buy("0.5"))
    original = h.store.commit

    def crash_on_stop(change: object) -> None:
        if change.state.status == "stopped":  # type: ignore[attr-defined]
            raise Crash()
        original(change)  # type: ignore[arg-type]

    h.store.commit = crash_on_stop  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await h.agents.stop(aid, close=True)
    h2 = await restart(tmp_path, h)
    try:
        status = (await h2.agents.view(aid)).record.state.status
        assert status in ("running", "stopped")
        if status == "running":
            assert f"agent:{aid}" in h2.paper.wallets.sub_wallets(), "running without funds"
            await book(h2)
            await h2.agents.stop(aid, close=True)
        assert (await h2.agents.view(aid)).record.state.status == "stopped"
        assert f"agent:{aid}" not in h2.paper.wallets.sub_wallets()
        assert h2.spot("BTC") == D("0"), "base sold twice or not at all"
        assert h2.spot("USDT") == D("999.95"), "funds counted twice or lost"
    finally:
        await h2.close()


async def test_crash_during_log_decision_writes_the_journal_exactly_once(tmp_path: Path) -> None:
    h = await build(tmp_path)
    aid = (await h.agents.start(request("200"))).record.config.agent_id
    await h.tick(600)
    order = (await h.agents.place(aid, buy("0.5")))[0]
    original = h.store.commit

    def crash_on_decision(change: object) -> None:
        if change.decisions:  # type: ignore[attr-defined]
            raise Crash()
        original(change)  # type: ignore[arg-type]

    h.store.commit = crash_on_decision  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await h.agents.log_decision(aid, decision("buy", "bought half"))
    h2 = await restart(tmp_path, h)
    try:
        assert await h2.agents.decisions(aid, 10, 0) == [], "a half-written decision"
        assert (await h2.agents.view(aid)).record.state.pending is not None
        await h2.tick(601)  # the wake that is still pending is not doubled
        record = await h2.agents.log_decision(aid, decision("buy", "bought half"))
        rows = await h2.agents.decisions(aid, 10, 0)
        assert len(rows) == 1
        assert record.orders_placed == (order.order_id,)
    finally:
        await h2.close()


async def test_crash_during_a_refusal_journal_write_leaves_no_half_row(tmp_path: Path) -> None:
    h = await build(tmp_path)
    aid = (await h.agents.start(request("200"))).record.config.agent_id
    await h.tick(600)
    armed = {"on": True}
    original = h.store.commit

    def crash_once(change: object) -> None:
        if armed["on"]:
            armed["on"] = False
            raise Crash()
        original(change)  # type: ignore[arg-type]

    h.store.commit = crash_once  # type: ignore[method-assign]
    with pytest.raises(Crash):
        await h.agents.place(aid, buy("5"))  # 500 USDT: refused by max_order_pct
    h2 = await restart(tmp_path, h)
    try:
        assert await h2.agents.decisions(aid, 10, 0) == []
        state = (await h2.agents.view(aid)).record.state
        assert state.status == "running"
        assert state.recent_refusals == ()
        with pytest.raises(DomainError) as exc:
            await h2.agents.place(aid, buy("5"))
        assert exc.value.info.code == "agent_limit"
        record = await h2.agents.log_decision(aid, decision("hold", "refused an oversize buy"))
        assert len(record.refusals) == 1, "the refusal is journaled once, in the open decision"
        assert record.refusals[0]["limit"] == "max_order_pct"
    finally:
        await h2.close()


# 3. Pause and resume matrix


async def test_resume_rules_per_reason(tmp_path: Path) -> None:
    assert may_resume(PauseReason.PERSON, "person") and not may_resume(PauseReason.PERSON, "llm")
    assert may_resume(PauseReason.LLM, "llm") and may_resume(PauseReason.LLM, "person")
    assert may_resume(PauseReason.DRIVER_SILENT, "llm")
    for reason in (PauseReason.LIMIT_HITS, PauseReason.CAPS, PauseReason.DAILY_LOSS):
        assert not may_resume(reason, "llm"), reason
        assert may_resume(reason, "person"), reason


async def test_person_pause_is_resumed_only_by_the_person(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.agents.pause(aid, "person")
        with pytest.raises(DomainError) as exc:
            await h.agents.resume(aid, "llm")
        assert exc.value.info.code == "agent_resume_refused"
        await h.agents.resume(aid, "person")
        assert (await h.agents.view(aid)).record.state.status == "running"
    finally:
        await h.close()


async def test_llm_pause_is_resumed_by_the_llm(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.agents.pause(aid, "llm")
        assert (await h.agents.view(aid)).record.state.pause_reason == "llm"
        await h.agents.resume(aid, "llm")
        assert (await h.agents.view(aid)).record.state.status == "running"
    finally:
        await h.close()


async def test_paused_session_refuses_new_orders_but_fills_resting_ones(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.tick(600)
        resting = await h.agents.place(
            aid,
            OrderRequest(
                SYMBOL,
                Side.BUY,
                OrderType.LIMIT,
                quantity=D("0.5"),
                price=D("96"),
                time_in_force=TimeInForce.GTC,
            ),
        )
        await h.agents.pause(aid, "person")
        with pytest.raises(DomainError) as exc:
            await h.agents.place(aid, buy("0.1"))
        assert exc.value.info.code == "agent_paused"
        await h.tick(601, ask="95", bid="94.9")
        (order,) = [
            o
            for o in await h.agents.orders(aid, "all", None, 10, 0)
            if o.order_id == resting[0].order_id
        ]
        assert order.status.value == "FILLED", "the resting order stopped matching while paused"
    finally:
        await h.close()


async def test_driver_silent_pause_after_six_wakes_and_llm_resume(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        for index in range(600, 603):
            await h.tick(index)
        assert "agent_driver_silent" in h.kinds() or any("silent" in k for k in h.kinds())
        assert (await h.agents.view(aid)).record.state.status == "running"
        for index in range(603, 606):
            await h.tick(index)
        state = (await h.agents.view(aid)).record.state
        assert (state.status, state.pause_reason) == ("paused", "driver_silent")
        await h.agents.resume(aid, "llm")
        assert (await h.agents.view(aid)).record.state.status == "running"
    finally:
        await h.close()


async def test_daily_loss_pause_refuses_llm_and_ends_by_itself(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (
            await h.agents.start(request("200", limits={"daily_loss_pct": "3"}))
        ).record.config.agent_id
        await h.tick(600)
        await h.agents.place(aid, buy("0.5"))
        await h.tick(601, ask="80", bid="79.9")
        assert (await h.agents.view(aid)).record.state.pause_reason == "daily_loss"
        with pytest.raises(DomainError) as exc:
            await h.agents.resume(aid, "llm")
        assert exc.value.info.code == "agent_resume_refused"
        midnight = (h.clock.now // DAY + 1) * DAY + 1_000
        await h.tick(index_at(midnight), ask="80", bid="79.9")
        assert (await h.agents.view(aid)).record.state.status == "running"
    finally:
        await h.close()


# 4. Limits at their boundaries through MCP place_order(agent_id)


async def mcp_order(server: object, aid: str, qty: str, **extra: str) -> object:
    args: dict[str, object] = {
        "symbol": SYMBOL,
        "side": "BUY",
        "type": "MARKET",
        "quantity": qty,
        "agent_id": aid,
        **extra,
    }
    return await call(server, "place_order", args)  # type: ignore[arg-type]


def assert_refused(result: object, limit: str) -> str:
    """A refusal carries the code agent_limit and a hint. The MCP error text has the numbers in
    its message; the limit name itself is only in the journal entry (checked elsewhere)."""
    assert getattr(result, "isError", False), f"expected a refusal, got {result!r}"
    text = text_of(result)  # type: ignore[arg-type]
    structured = getattr(result, "structuredContent", None) or {}
    assert "agent_limit" in text or "agent_limit" in str(structured), text
    assert "hint" in str(structured) or "Hint" in text, text
    assert limit  # documents which limit the test is about
    return text


async def test_max_order_size_passes_at_60_and_refuses_at_61_through_mcp(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await book(h)
        assert not getattr(await mcp_order(server, aid, "0.6"), "isError", False)
        text = assert_refused(await mcp_order(server, aid, "0.61"), "max_order_pct")
        assert "61" in text and "60" in text
    finally:
        await h.close()


async def test_orders_per_hour_is_rolling_and_min_gap_is_60_seconds(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        t0 = h.clock.now
        for i in range(6):
            h.clock.now = t0 + i * MINUTE + 1_000  # one minute apart, so the gap is exact
            await book(h)
            assert not getattr(await mcp_order(server, aid, "0.05"), "isError", False)
        h.clock.now = t0 + 6 * MINUTE + 1_000
        await book(h)
        text = assert_refused(await mcp_order(server, aid, "0.05"), "orders_per_hour")
        assert "6" in text
        # The first order was at t0 + 1 s: it still counts one millisecond before it is an hour
        # old, and falls out of the rolling window exactly at one hour.
        first = t0 + 1_000
        h.clock.now = first + HOUR - 1
        await book(h)
        assert_refused(await mcp_order(server, aid, "0.05"), "orders_per_hour")
        h.clock.now = first + HOUR
        await book(h)
        assert not getattr(await mcp_order(server, aid, "0.05"), "isError", False)
    finally:
        await h.close()


async def test_min_gap_boundary(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await book(h)
        assert not getattr(await mcp_order(server, aid, "0.05"), "isError", False)
        h.clock.now += MINUTE - 1
        await book(h)
        assert_refused(await mcp_order(server, aid, "0.05"), "min_gap_s")
        h.clock.now += 1
        await book(h)
        assert not getattr(await mcp_order(server, aid, "0.05"), "isError", False)
    finally:
        await h.close()


async def test_max_position_at_120_passes_and_121_refuses(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        for qty in ("0.5", "0.5", "0.2"):  # 120 is the boundary
            h.clock.now += MINUTE
            await book(h)
            assert not getattr(await mcp_order(server, aid, qty), "isError", False)
        h.clock.now += MINUTE
        await book(h)
        text = assert_refused(await mcp_order(server, aid, "0.05"), "max_position_pct")
        assert "125" in text and "120" in text
    finally:
        await h.close()


async def test_open_orders_limit_is_five(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        for _ in range(5):
            h.clock.now += MINUTE
            await book(h)
            result = await mcp_order(server, aid, "0.06", type="LIMIT", price="96")
            assert not getattr(result, "isError", False)
        h.clock.now += MINUTE
        await book(h)
        text = assert_refused(
            await mcp_order(server, aid, "0.06", type="LIMIT", price="96"), "max_open_orders"
        )
        assert "5" in text
    finally:
        await h.close()


async def test_price_band_boundary_for_limit_prices(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await book(h)
        for price in ("105", "95"):
            h.clock.now += MINUTE
            await book(h)
            assert not getattr(
                await mcp_order(server, aid, "0.06", type="LIMIT", price=price), "isError", False
            ), price
        h.clock.now += MINUTE
        await book(h)
        assert_refused(
            await mcp_order(server, aid, "0.06", type="LIMIT", price="105.01"), "price_band_pct"
        )
        h.clock.now += MINUTE
        await book(h)
        assert_refused(
            await mcp_order(server, aid, "0.06", type="LIMIT", price="94.99"), "price_band_pct"
        )
    finally:
        await h.close()


async def test_stop_price_outside_the_band_is_refused(tmp_path: Path) -> None:
    # Expected: a stop-limit whose stop (110) is 10% above last (100) is refused by price sanity.
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await book(h)
        result = await mcp_order(
            server, aid, "0.05", type="STOP_LOSS_LIMIT", price="100", stop="110", tif="GTC"
        )
        assert_refused(result, "price_band_pct")
    finally:
        await h.close()


async def test_stale_stream_refuses_orders_until_the_stream_is_live(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await book(h)
        h.clock.now += 2 * HOUR  # no book for two hours
        assert_refused(await mcp_order(server, aid, "0.05"), "fresh_data")
    finally:
        await h.close()


async def test_five_refusals_in_an_hour_pause_on_the_fifth_not_the_fourth(tmp_path: Path) -> None:
    server, h = await server_for(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await book(h)
        for _ in range(4):
            assert_refused(await mcp_order(server, aid, "5"), "max_order_pct")
        assert (await h.agents.view(aid)).record.state.status == "running"
        assert_refused(await mcp_order(server, aid, "5"), "max_order_pct")
        state = (await h.agents.view(aid)).record.state
        assert (state.status, state.pause_reason) == ("paused", "limit_hits")
    finally:
        await h.close()


async def test_llm_tighten_cannot_loosen_and_admin_loosen_is_journaled(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await book(h)
        with pytest.raises(DomainError) as exc:
            await h.agents.tighten(aid, {"max_order_pct": "40"})
        assert exc.value.info.code == "limit_loosened"
        await h.agents.tighten(aid, {"max_order_pct": "20"})
        # The order cap is a share of the 200 budget: 20% is 40, so 45 is refused.
        with pytest.raises(DomainError) as refused:
            await h.agents.place(aid, buy("0.45"))
        assert refused.value.info.code == "agent_limit"
        await h.agents.loosen(aid, {"max_order_pct": "40"})  # the cap is now 80
        await h.agents.place(aid, buy("0.75"))
        assert "agent_limits" in h.kinds(), "the admin loosening is not in the feed"
    finally:
        await h.close()


# 5. Wake-ups


async def test_wakes_merge_while_a_decision_is_pending(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.tick(600)
        assert len(wakes(h)) == 1
        resting = await h.agents.place(
            aid,
            OrderRequest(
                SYMBOL,
                Side.BUY,
                OrderType.LIMIT,
                quantity=D("0.5"),
                price=D("96"),
                time_in_force=TimeInForce.GTC,
            ),
        )
        await h.tick(601, ask="95", bid="94.9")  # the resting order fills: its own event
        assert len(wakes(h)) == 1, "an own fill and a candle must merge into one wake"
        await h.agents.log_decision(aid, decision("buy", "filled"))
        await h.tick(602)
        assert len(wakes(h)) == 2
        assert resting[0].order_id is not None
    finally:
        await h.close()


async def test_own_market_fill_wakes_the_session(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.tick(600)
        await h.agents.log_decision(aid, decision())
        before = len(wakes(h))
        await h.agents.place(aid, buy("0.05"))  # a market fill, placed by the session itself
        assert len(wakes(h)) == before + 1, "an own market fill did not wake the session"
    finally:
        await h.close()


async def test_own_ioc_expiry_wakes_the_session(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.tick(600)
        await h.agents.log_decision(aid, decision())
        before = len(wakes(h))
        ioc = OrderRequest(
            SYMBOL,
            Side.BUY,
            OrderType.LIMIT,
            quantity=D("0.06"),
            price=D("96"),
            time_in_force=TimeInForce.IOC,
        )
        placed = (await h.agents.place(aid, ioc))[0]  # cannot fill at 96 against 100
        status = [
            o.status.value
            for o in await h.agents.orders(aid, "all", None, 10, 0)
            if o.order_id == placed.order_id
        ]
        assert status == ["EXPIRED"], status
        assert len(wakes(h)) == before + 1, "an own order expiry did not wake the session"
    finally:
        await h.close()


async def test_refusal_with_no_open_decision_is_a_standalone_journal_row(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.tick(600)
        await h.agents.log_decision(aid, decision())  # no decision is open now
        with pytest.raises(DomainError):
            await h.agents.place(aid, buy("5"))
        rows = await h.agents.decisions(aid, 10, 0)
        assert len(rows) == 2 and rows[0].trigger == "manual"
        assert rows[0].refusals and rows[0].refusals[0]["limit"] == "max_order_pct"
    finally:
        await h.close()


async def test_a_three_hour_sleep_replays_nothing_and_writes_one_gap(tmp_path: Path) -> None:
    h = await build(tmp_path)
    aid = (await h.agents.start(request("200"))).record.config.agent_id
    await h.tick(600)
    sleep_from = h.clock.now
    await h.agents.log_decision(aid, decision())
    h2 = await restart(tmp_path, h)
    try:
        await h2.tick(index_at(sleep_from + 3 * HOUR))
        gaps = [e for e in h2.feed() if e.kind == "gap"]
        assert len(gaps) == 1, "one gap event is expected"
        assert len(wakes(h2)) == 2, "missed candles must not be replayed as wakes"
    finally:
        await h2.close()


async def test_hourly_window_is_rebuilt_after_a_restart(tmp_path: Path) -> None:
    h = await build(tmp_path)
    aid = (await h.agents.start(request("200"))).record.config.agent_id
    await h.tick(600)
    base = h.clock.now
    for i in range(5):
        h.clock.now = base - 30 * MINUTE + i * MINUTE
        await book(h)
        await h.agents.place(aid, buy("0.05"))
    h.clock.now = base  # 30 minutes after the first order: all five still count
    h2 = await restart(tmp_path, h)
    try:
        view = await h2.agents.view(aid)
        assert view.orders_left == 1, "five orders within the hour were forgotten"
    finally:
        await h2.close()


async def test_after_a_three_hour_sleep_the_hourly_window_is_empty(tmp_path: Path) -> None:
    h = await build(tmp_path)
    aid = (await h.agents.start(request("200"))).record.config.agent_id
    await h.tick(600)
    base = h.clock.now
    for i in range(5):
        h.clock.now = base - 30 * MINUTE + i * MINUTE
        await book(h)
        await h.agents.place(aid, buy("0.05"))
    h2 = await restart(tmp_path, h)
    try:
        h2.clock.now = base + 3 * HOUR
        await book(h2)
        assert (await h2.agents.view(aid)).orders_left == 6
    finally:
        await h2.close()


# 6. Briefing for a session


async def test_briefing_text_and_hash_are_stored_with_the_next_decision(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.tick(600)
        core = Trading(h.paper, None, h.agents)
        briefing = BriefingService(core, WalletService(h.paper), h.clock.__call__)
        result = await briefing.for_session(h.agents, aid, None, 300)
        text = result.briefing.text
        record = await h.agents.log_decision(aid, decision("hold", "waiting"))
        assert record.briefing_text == text
        assert record.briefing_hash == hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        second = await h.agents.log_decision(aid, decision("hold", "again"))
        assert second.briefing_hash is None
    finally:
        await h.close()


async def test_limits_line_is_never_cut_at_300_tokens(tmp_path: Path) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200"))).record.config.agent_id
        await h.tick(600)
        for i in range(3):
            h.clock.now = closed_at_ms(600) + i * MINUTE
            await book(h)
            await h.agents.place(aid, buy("0.1"))
            await h.agents.log_decision(aid, decision("buy", "x" * 600))
        core = Trading(h.paper, None, h.agents)
        briefing = BriefingService(core, WalletService(h.paper), h.clock.__call__)
        text = (await briefing.for_session(h.agents, aid, None, 300)).briefing.text
        limits = [line for line in text.splitlines() if line.startswith("Limits:")]
        assert len(limits) == 1
        assert limits[0].endswith("% of 60%"), limits[0]
        assert len(text) <= budget_chars(300), len(text)
    finally:
        await h.close()


def closed_at_ms(index: int) -> int:
    return BASE + index * STEP + STEP + 2_000
