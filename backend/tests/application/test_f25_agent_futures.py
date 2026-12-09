"""F25 phase B3: agent sessions on USDⓈ-M futures. A session is funded from the futures wallet,
trades through the futures account of its owner, is refused past max leverage and past its
liquidation-distance limit, shows its legs in the briefing, releases its free cash on stop, and
keeps its position across a restart.

Hand numbers: an isolated long of 50 at 100 with 5x leverage locks 1,000 (50 x 100 / 5). Its
liquidation price is (100 - 1,000 / 50) / (1 - 0.004) = 80 / 0.996 = 80.3213 (TABLE_A's first
bracket, MMR 0.4%, no cumulative amount). The distance is (100 - 80.3213) / 100 = 19.68%, above
the 10% minimum. The equity is the wallet total 1,000 plus the unrealised P&L.
"""

from decimal import Decimal
from pathlib import Path

import pytest

from application.f25_match_support import NoHistory, ScriptedStream, levels
from application.f25_support import SYMBOLS, TABLE_A
from application.f25_support import book as bracket_book
from application.f31_support import SYMBOL, Harness, build, request
from application.paper_support import ZERO_FEES
from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.ports import MarkUpdate
from papertrading.domain.agent.session import Status
from papertrading.domain.agent.session_briefing import session_block
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.models import OrderRequest, OrderType, Side

D = Decimal
MINUTE = 60_000
QUOTE = "USDT"


async def _symbols() -> dict[str, object]:
    return dict(SYMBOLS)


def _futures(h: Harness) -> FuturesLive:
    return FuturesLive(
        SqliteFuturesJournal(h.db),
        _symbols,  # pyright: ignore[reportArgumentType]
        lambda: bracket_book(TABLE_A),
        ScriptedStream,
        FakeMarkStream([]),
        NoHistory(),
        h.paper.wallets,
        h.clock,
        fees=ZERO_FEES,
    )


async def _open(tmp_path: Path, credit: str = "1000") -> tuple[Harness, FuturesLive]:
    h = await build(tmp_path)
    fut = _futures(h)
    await fut.start()
    h.agents.attach_futures(fut)
    if D(credit) > 0:
        h.paper.wallets.futures.credit(QUOTE, D(credit))
    return h, fut


async def _close(h: Harness, fut: FuturesLive) -> None:
    await fut.close()
    await h.close()


async def _book(fut: FuturesLive, t: int) -> None:
    """Asks and bids of 1,000 at 100, so market orders of up to 1,000 fill at 100."""
    await fut.service.handle(
        OrderBook(SYMBOL, t, levels([("100", "1000")]), levels([("100", "1000")]))
    )


def _mark(fut: FuturesLive, price: str, t: int) -> None:
    fut.service.on_mark(MarkUpdate(SYMBOL, D(price), D("0"), t))


def _buy(quantity: str) -> OrderRequest:
    return OrderRequest(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D(quantity))


async def _session(h: Harness, fut: FuturesLive, quote: str = "1000") -> str:
    """A futures session funded with `quote`, at 5x leverage, on a book and a mark of 100."""
    view = await h.agents.start(request(quote=quote, market="futures"))
    agent_id = view.record.config.agent_id
    fut.service.set_leverage(f"agent:{agent_id}", SYMBOL, 5)
    await _book(fut, h.clock.now)
    _mark(fut, "100", h.clock.now)
    return agent_id


async def test_session_is_funded_from_the_futures_wallet_and_released_on_stop(
    tmp_path: Path,
) -> None:
    h, fut = await _open(tmp_path)
    try:
        agent_id = await _session(h, fut)
        key = f"agent:{agent_id}"
        # 1,000 moves from the futures wallet (1,000 - 1,000 = 0) into the owner's account.
        assert h.paper.wallets.futures.balance(QUOTE).free == D("0")
        assert fut.service.account(key).wallet.balance(QUOTE).free == D("1000")

        # A 5x long: 50 at 100, notional 5,000, margin 1,000, fee 0.
        await h.agents.place(agent_id, _buy("50"))
        [leg] = fut.service.account(key).positions()
        assert (leg.size, leg.entry_price) == (D("50"), D("100"))
        assert fut.service.account(key).wallet.balance(QUOTE).locked == D("1000")

        # Stop with close: the position is sold at the bid 100 (P&L 0), its margin comes back,
        # and the free 1,000 goes back to the futures wallet.
        # The book is older than its 2 s freshness limit by now: a live stream keeps it fresh.
        h.clock.now += MINUTE
        await _book(fut, h.clock.now)
        result = await h.agents.stop(agent_id, close=True)
        assert result.released == {QUOTE: D("1000")}
        assert result.view.record.state.status == Status.STOPPED
        assert fut.service.account(key).positions() == []
        assert h.paper.wallets.futures.balance(QUOTE).free == D("1000")
    finally:
        await _close(h, fut)


async def test_leverage_past_the_maximum_is_refused_and_journaled(tmp_path: Path) -> None:
    h, fut = await _open(tmp_path)
    try:
        agent_id = await _session(h, fut)
        await h.agents.place(agent_id, _buy("50"))
        # 200 after the order: 200 x 100 = 20,000 over the 1,000 equity is 20x, above the
        # max_leverage of 10.
        h.clock.now += MINUTE
        with pytest.raises(DomainError) as refused:
            await h.agents.place(agent_id, _buy("150"))
        assert refused.value.info.details["limit"] == "max_leverage"
        assert fut.service.account(f"agent:{agent_id}").positions()[0].size == D("50")
        events = await h.agents.events(agent_id)
        assert any(e.kind == "refused" and e.detail.startswith("max_leverage") for e in events)
        # The session's own fill woke it, so the refusal waits in the open wake for its decision
        # (as a spot refusal does), instead of making its own decision row.
        view = await h.agents.view(agent_id)
        assert any(r["limit"] == "max_leverage" for r in view.record.state.open_refusals)
    finally:
        await _close(h, fut)


async def test_liquidation_distance_inside_the_minimum_is_refused_and_journaled(
    tmp_path: Path,
) -> None:
    h, fut = await _open(tmp_path)
    try:
        agent_id = await _session(h, fut)
        key = f"agent:{agent_id}"
        # 10x on 1,000 with 100 long: the notional 10,000 is 10x the equity (not above the
        # maximum), but the liquidation price is (100 - 1,000 / 100) / 0.996 = 90 / 0.996 =
        # 90.3614, a distance of (100 - 90.3614) / 100 = 9.64%, below the 10% minimum.
        fut.service.set_leverage(key, SYMBOL, 10)
        with pytest.raises(DomainError) as refused:
            await h.agents.place(agent_id, _buy("100"))
        assert refused.value.info.details["limit"] == "max_liquidation_distance_pct"
        assert refused.value.info.details["current"].startswith("9.6")
        events = await h.agents.events(agent_id)
        assert any(
            "max_liquidation_distance_pct" in e.detail for e in events if e.kind == "refused"
        )
        # At 5x, 50 long: the distance is 19.68%, so it goes through.
        fut.service.set_leverage(key, SYMBOL, 5)
        await h.agents.place(agent_id, _buy("50"))
        assert len(fut.service.account(key).positions()) == 1
    finally:
        await _close(h, fut)


async def test_briefing_shows_side_size_entry_mark_liquidation_margin_and_pnl(
    tmp_path: Path,
) -> None:
    h, fut = await _open(tmp_path)
    try:
        agent_id = await _session(h, fut)
        await h.agents.place(agent_id, _buy("50"))
        # Mark 105: unrealised 50 x (105 - 100) = 250; equity 1,000 + 250 = 1,250. The maintenance
        # margin at 105 is 0.4% x 5,250 = 21, so the margin ratio is 21 / 1,250 = 1.68%.
        _mark(fut, "105", h.clock.now)
        facts = await h.agents.facts(agent_id)
        assert facts.equity == D("1250")
        [line] = facts.positions
        assert (line.side, line.quantity, line.avg_entry) == ("LONG", D("50"), D("100"))
        assert (line.mark, line.unrealised) == (D("105"), D("250"))
        assert line.liquidation is not None
        assert abs(line.liquidation - D("80.3213")) < D("0.0001")
        assert line.margin_ratio is not None
        assert abs(line.margin_ratio - D("0.0168")) < D("0.00001")
        text = session_block(facts, 4000)
        assert "BTCUSDT LONG 50 avg 100 mark 105" in text
        assert "margin ratio 1.7%" in text
    finally:
        await _close(h, fut)


async def test_restart_keeps_the_futures_position(tmp_path: Path) -> None:
    h, fut = await _open(tmp_path)
    agent_id = await _session(h, fut)
    await h.agents.place(agent_id, _buy("50"))
    await _close(h, fut)

    h2, fut2 = await _open(tmp_path, credit="0")
    try:
        assert await h2.agents.recover() == [agent_id]
        view = await h2.agents.view(agent_id)
        assert view.record.state.status == Status.RUNNING
        key = f"agent:{agent_id}"
        [leg] = fut2.service.account(key).positions()
        assert (leg.size, leg.entry_price) == (D("50"), D("100"))
        assert fut2.service.account(key).wallet.balance(QUOTE).locked == D("1000")
    finally:
        await _close(h2, fut2)


async def test_start_without_enough_futures_cash_is_refused(tmp_path: Path) -> None:
    h, fut = await _open(tmp_path, credit="500")
    try:
        with pytest.raises(DomainError):
            await h.agents.start(request(quote="1000", market="futures"))
        # Nothing moved: the futures wallet keeps its 500.
        assert h.paper.wallets.futures.balance(QUOTE).free == D("500")
    finally:
        await _close(h, fut)
