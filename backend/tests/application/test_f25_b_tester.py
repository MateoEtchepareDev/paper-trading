"""F25 phase B tester: money across manual, agent and live-run owners on shared symbols; live
liquidation (isolated vs cross); live funding (hedge legs, missed funding times); agent B3 limit
boundaries; restart recovery; and probes of the known gaps.

Hand numbers are in the comments. Fees are zero, so every total is exact. Known product bugs are
strict xfails with the reason in the mark."""

import inspect
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from domain.fixtures import BTCUSDT

from application.f25_live_support import feed_kinds, reconcile
from application.f25_match_support import Clock, NoHistory, ScriptedStream
from application.f25_support import TABLE_A
from application.f25_support import book as bracket_book
from application.f31_support import SYMBOL, Harness, build, request
from application.paper_support import ZERO_FEES
from papertrading.adapters.inbound.mcp.agent_tools import AgentTools
from papertrading.adapters.inbound.rest.routes.agents import StartAgentIn
from papertrading.adapters.inbound.rest.routes.live import StartLiveIn
from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_live import LiveFutures
from papertrading.application.futures_matching import FuturesLive, FuturesMatching
from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.ports import MarkUpdate
from papertrading.domain.agent.limits import Facts, Limits, OrderIntent, check_order
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import BookSettings
from papertrading.domain.exchange.futures import MarginMode, PositionMode
from papertrading.domain.exchange.futures_account import FuturesAccount
from papertrading.domain.exchange.wallet import Wallet, WalletKind, Wallets
from papertrading.domain.models import OrderRequest, OrderStatus, OrderType, Side, TimeInForce

D = Decimal
HOUR = 3_600_000
EIGHT_HOURS = 8 * HOUR
T0 = 1_800_000_000_000 // EIGHT_HOURS * EIGHT_HOURS  # a funding time (00, 08 or 16 UTC)
BTC = "BTCUSDT"
ETH = "ETHUSDT"
SYMS = {BTC: BTCUSDT, ETH: replace(BTCUSDT, symbol=ETH, base_asset="ETH")}
MINUTE = 60_000


def _new_account() -> FuturesAccount:
    return FuturesAccount(SYMS, bracket_book(TABLE_A), ZERO_FEES, "USDT", D("0"))


class Live:
    """Futures live on one journal file with zero fees: the LiveFutures, the matcher service
    (for fund and release), the futures wallets and a clock."""

    def __init__(self, path: Path, now: int = T0) -> None:
        self.db = Database(path)
        self.clock = Clock(now)
        self.wallets = Wallets({})
        self.futures = LiveFutures(SqliteFuturesJournal(self.db), _new_account)
        spot = Account(Wallet({"USDT": D("0")}), SYMS, ZERO_FEES, owner_id="paper")
        matching = LiveMatchingService(ScriptedStream(), spot, SYMS, BookSettings(), self.clock)
        self.service = FuturesMatching(
            self.futures,
            matching,
            FakeMarkStream([]),
            NoHistory(),
            self.wallets,
            self.clock,
        )

    def close(self) -> None:
        self.db.close()


def fill_now(
    live: Live,
    owner: str,
    side: Side,
    qty: str,
    price: str,
    now: int,
    symbol: str = BTC,
    position_side: str = "BOTH",
) -> None:
    """A market order at `price`, placed and filled in full as a taker (zero fees)."""
    req = OrderRequest(symbol, side, OrderType.MARKET, quantity=D(qty), position_side=position_side)
    order = live.futures.place(owner, req, D(price), now)
    live.futures.fill(owner, order.order_id, D(price), D(qty), False, now)


CENT = D("0.000001")  # the liquidation price has 28 digits; wallets are compared to 1e-6


def cash(live: Live, owner: str) -> D:
    return live.futures.account(owner).wallet.balance("USDT").total.quantize(CENT)


def locked(live: Live, owner: str) -> D:
    return live.futures.account(owner).wallet.balance("USDT").locked.quantize(CENT)


def free(live: Live, owner: str) -> D:
    return live.futures.account(owner).wallet.balance("USDT").free.quantize(CENT)


# --- 1. money -----------------------------------------------------------------------------------


def test_money_reconciles_across_manual_and_run_on_a_shared_symbol(tmp_path: Path) -> None:
    # Spot 10,000 USDT. Transfer 6,000 to futures: spot 4,000, futures 6,000.
    # Fund manual 3,000 and run1 2,000: futures 1,000.
    # manual: 10x isolated LONG 0.1 BTC at 50,000: notional 5,000, margin 500. free 2,500.
    # run1:   5x isolated SHORT 0.2 BTC at 50,000: notional 10,000, margin 2,000. free 0.
    # Mark 51,000: manual unrealised +100, run1 unrealised -200. Neither liquidates: manual LP is
    #   (5,000 - 500) / (0.1 x 0.996) = 45,180.72; run1 LP is (2,000 + 10,000) / (0.2 x 1.004)
    #   = 59,760.96.
    # manual closes 0.1 at 51,000: realised +100, margin 500 back: manual total 3,100.
    # run1 closes 0.2 at 51,000: realised -200, margin 2,000 back: run1 total 1,800.
    # Release: futures 1,000 + 3,100 + 1,800 = 5,900. Transfer back: spot 4,000 + 5,900 = 9,900.
    # Check: 10,000 + (100 - 200) = 9,900 over all wallets; the futures wallet ends at 0.
    live = Live(tmp_path / "money.db")
    try:
        live.wallets.spot.credit("USDT", D("10000"))
        live.wallets.transfer("USDT", D("6000"), WalletKind.SPOT, WalletKind.FUTURES)
        live.service.fund("manual", D("3000"))
        live.service.fund("run1", D("2000"))
        assert live.wallets.futures.balance("USDT").free == D("1000")

        live.futures.set_leverage("manual", BTC, 10, T0 + HOUR)
        live.futures.set_leverage("run1", BTC, 5, T0 + HOUR)
        live.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "0.1", "50000", T0 + HOUR)
        fill_now(live, "run1", Side.SELL, "0.2", "50000", T0 + HOUR)
        assert free(live, "manual") == D("2500") and locked(live, "manual") == D("500")
        assert free(live, "run1") == D("0") and locked(live, "run1") == D("2000")

        assert live.futures.on_mark(BTC, D("51000"), D("0.0001"), T0 + 2 * HOUR) == []
        fill_now(live, "manual", Side.SELL, "0.1", "51000", T0 + 3 * HOUR)
        fill_now(live, "run1", Side.BUY, "0.2", "51000", T0 + 3 * HOUR)
        assert cash(live, "manual") == D("3100")
        assert cash(live, "run1") == D("1800")

        assert live.service.release("manual") == D("3100")
        assert live.service.release("run1") == D("1800")
        assert live.wallets.futures.balance("USDT").free == D("5900")
        live.wallets.transfer("USDT", D("5900"), WalletKind.FUTURES, WalletKind.SPOT)
        assert live.wallets.spot.balance("USDT").free == D("9900")
        assert live.wallets.futures.balance("USDT").free == D("0")

        reconcile(live.futures, "manual")
        reconcile(live.futures, "run1")
        # Funded 3,000 and released 3,100; funded 2,000 and released 1,800.
        assert live.futures.deposits("manual") == D("-100")
        assert live.futures.deposits("run1") == D("200")
    finally:
        live.close()


async def test_stop_without_close_keeps_the_margin_with_the_session(tmp_path: Path) -> None:
    # Session funded 1,000 from the futures wallet (which had 1,000), 5x, long 50 at 100:
    # margin 1,000, locked; the futures wallet is empty.
    # stop(close=False): the position stays open, so the release is refused and no cash moves.
    # The session's account still holds 1,000 locked and the 50 long; the futures wallet stays 0.
    # The position can still be closed through the service: a reduce-only sell at the bid 100
    # (P&L 0), then the release returns 1,000 to the futures wallet.
    h, fut = await _open(tmp_path, credit="1000")
    try:
        agent_id = await _session(h, fut)
        key = f"agent:{agent_id}"
        assert h.paper.wallets.futures.balance("USDT").free == D("0")
        await h.agents.place(agent_id, _buy("50"))

        h.clock.now += MINUTE
        await _book(fut, h.clock.now)
        result = await h.agents.stop(agent_id, close=False)
        assert result.released == {}
        assert h.paper.wallets.futures.balance("USDT").free == D("0")
        account = fut.service.account(key)
        assert account.wallet.balance("USDT").locked == D("1000")
        [leg] = account.positions()
        assert (leg.size, leg.entry_price) == (D("50"), D("100"))
        assert len(fut.service.position_views(key)) == 1

        h.clock.now += MINUTE
        await _book(fut, h.clock.now)
        sell = OrderRequest(SYMBOL, Side.SELL, OrderType.MARKET, quantity=D("50"), reduce_only=True)
        await fut.service.place(key, sell)
        assert account.positions() == []
        assert fut.service.release(key) == D("1000")
        assert h.paper.wallets.futures.balance("USDT").free == D("1000")
    finally:
        await _close(h, fut)


async def test_close_futures_after_a_stop_returns_the_funds_exactly(tmp_path: Path) -> None:
    # Session funded 1,000 from the futures wallet, 5x. Long 50 at 100: margin 1,000 locked.
    # stop(close=False) leaves the leg open. The mark and bid move to 110.
    # close_futures: a reduce-only market sell of 50 at the bid 110, realised = 50 x (110 - 100)
    #   = 500. Margin 1,000 is released with it: the session's free quote is 1,000 + 500 = 1,500.
    # The release returns exactly 1,500 to the futures wallet; the session keeps nothing.
    # A second call on the flat session releases 0 and changes nothing.
    h, fut = await _open(tmp_path, credit="1000")
    try:
        agent_id = await _session(h, fut)
        key = f"agent:{agent_id}"
        await h.agents.place(agent_id, _buy("50"))
        h.clock.now += MINUTE
        await _book(fut, h.clock.now)
        stopped = await h.agents.stop(agent_id, close=False)
        assert stopped.released == {}
        assert len(fut.service.position_views(key)) == 1

        h.clock.now += MINUTE
        await _book(fut, h.clock.now, "110")
        _mark(fut, "110", h.clock.now)
        result = await h.agents.close_futures(agent_id)
        assert result.released == {"USDT": D("1500")}
        assert fut.service.account(key).positions() == []
        assert fut.service.account(key).wallet.balance("USDT").total == D("0")
        assert h.paper.wallets.futures.balance("USDT").free == D("1500")
        assert h.paper.wallets.futures.balance("USDT").locked == D("0")

        again = await h.agents.close_futures(agent_id)
        assert again.released == {}
        assert h.paper.wallets.futures.balance("USDT").free == D("1500")
    finally:
        await _close(h, fut)


# --- 2. liquidation live ------------------------------------------------------------------------


def test_isolated_liquidation_leaves_the_cross_position_and_wallet_alone(tmp_path: Path) -> None:
    # 10,000 USDT. BTC isolated 10x LONG 1 at 50,000: margin 5,000 (its own wallet balance).
    # ETH cross 10x LONG 10 at 2,000: margin 2,000 (cross). Locked 7,000, free 3,000.
    # BTC isolated LP = (5,000 - 50,000) / (0.004 - 1) = 45,180.72.
    # Margin ratio = 0.004 m / (5,000 + m - 50,000). At 45,200: 180.8 / 200 = 0.904, a margin call.
    #   At 45,210: 180.84 / 210 = 0.861, still a call but no second event. Neither liquidates.
    # At 45,000 (below LP): realised = 1 x (45,180.72 - 50,000) = -4,819.28; clearance fee =
    #   0.004 x 45,180.72 = 180.72; margin left = 5,000 - 4,819.28 - 180.72 = 0.
    # Wallet: total 10,000 - 5,000 = 5,000, free 3,000, locked 2,000 (the ETH cross margin).
    # Events: one liquidation and one margin_call in the feed, not one per tick.
    live = Live(tmp_path / "iso.db")
    try:
        live.futures.deposit("manual", D("10000"), T0)
        live.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
        live.futures.on_mark(ETH, D("2000"), D("0.0001"), T0 + HOUR)
        for symbol in (BTC, ETH):
            live.futures.set_leverage("manual", symbol, 10, T0 + HOUR)
        live.futures.set_margin_mode("manual", ETH, MarginMode.CROSS, T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "1", "50000", T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "10", "2000", T0 + HOUR, symbol=ETH)
        assert locked(live, "manual") == D("7000")

        account = live.futures.account("manual")
        first = live.futures.on_mark(BTC, D("45200"), D("0.0001"), T0 + 2 * HOUR)
        assert [d.kind for d in first] == ["margin_call"]
        assert live.futures.on_mark(BTC, D("45200"), D("0.0001"), T0 + 2 * HOUR + MINUTE) == []
        assert live.futures.on_mark(BTC, D("45210"), D("0.0001"), T0 + 3 * HOUR) == []
        assert account.liquidations == []

        drafts = live.futures.on_mark(BTC, D("45000"), D("0.0001"), T0 + 4 * HOUR)
        assert [d.kind for d in drafts] == ["liquidation"]
        [event] = account.liquidations
        assert event.symbol == BTC
        assert abs(event.price - D("45180.72")) < D("0.01")
        assert abs(event.clearance_fee - D("180.72")) < D("0.01")

        assert account.positions(BTC) == []
        assert [p.size for p in account.positions(ETH)] == [D("10")]
        assert cash(live, "manual") == D("5000")
        assert locked(live, "manual") == D("2000")
        assert free(live, "manual") == D("3000")
        kinds = feed_kinds(live.db)
        assert kinds.count("liquidation") == 1
        assert kinds.count("margin_call") == 1
        reconcile(live.futures, "manual")
    finally:
        live.close()


def test_cross_liquidation_price_counts_the_other_cross_leg(tmp_path: Path) -> None:
    # 10,000 USDT, both cross, 10x. BTC LONG 1 at 50,000 (margin 5,000). ETH LONG 10 at 2,000
    # (margin 2,000). ETH stays at 2,000 so its unrealised P&L is 0; its maintenance margin is
    # 0.004 x 20,000 = 80.
    # Binance form: LP = (Pos x EP - WB + TMM_other - UPNL_other) / (Pos x (1 - MMR)).
    #   = (50,000 - 10,000 + 80 - 0) / (1 x 0.996) = 40,240.96.
    # The code gives (50,000 - 10,000) / 0.996 = 40,160.64, so a BTC mark of 40,200 liquidates
    # by hand and not in the code.
    live = Live(tmp_path / "cross.db")
    try:
        live.futures.deposit("manual", D("10000"), T0)
        live.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
        live.futures.on_mark(ETH, D("2000"), D("0.0001"), T0 + HOUR)
        for symbol in (BTC, ETH):
            live.futures.set_leverage("manual", symbol, 10, T0 + HOUR)
            live.futures.set_margin_mode("manual", symbol, MarginMode.CROSS, T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "1", "50000", T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "10", "2000", T0 + HOUR, symbol=ETH)

        view = live.futures.account("manual").views(BTC, D("50000"))[0]
        assert view.liquidation_price is not None
        assert abs(view.liquidation_price - D("40240.96")) < D("0.01")
        drafts = live.futures.on_mark(BTC, D("40200"), D("0.0001"), T0 + 2 * HOUR)
        assert [d.kind for d in drafts] == ["liquidation"]
    finally:
        live.close()


def test_cross_margin_ratio_counts_both_cross_legs_by_hand(tmp_path: Path) -> None:
    # The repro of the cross liquidation test: 10,000 USDT, BTC LONG 1 at 50,000 and ETH LONG 10
    # at 2,000, both cross 10x. The bracket rate is 0.4% with no cum, so:
    #   Mark BTC 50,000, ETH 2,000: MM = 0.004 x 50,000 + 0.004 x 20,000 = 200 + 80 = 280.
    #   UPNL = 0 + 0 = 0. Cross margin balance = 10,000. Ratio = 280 / 10,000 = 0.028.
    # BTC mark 45,000 (ETH still 2,000): MM = 180 + 80 = 260. UPNL = 1 x (45,000 - 50,000) = -5,000.
    #   Balance = 10,000 - 5,000 = 5,000. Ratio = 260 / 5,000 = 0.052.
    # The ETH leg's view at its mark 2,000 sees the same account: 0.052 too.
    live = Live(tmp_path / "ratio.db")
    try:
        live.futures.deposit("manual", D("10000"), T0)
        live.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
        live.futures.on_mark(ETH, D("2000"), D("0.0001"), T0 + HOUR)
        for symbol in (BTC, ETH):
            live.futures.set_leverage("manual", symbol, 10, T0 + HOUR)
            live.futures.set_margin_mode("manual", symbol, MarginMode.CROSS, T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "1", "50000", T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "10", "2000", T0 + HOUR, symbol=ETH)
        account = live.futures.account("manual")

        [btc] = account.views(BTC, D("50000"))
        assert btc.margin_ratio == D("0.028")
        assert btc.unrealised == D("0")

        live.futures.on_mark(BTC, D("45000"), D("0.0001"), T0 + 2 * HOUR)
        [btc] = account.views(BTC, D("45000"))
        assert btc.margin_ratio == D("0.052")
        assert btc.unrealised == D("-5000")
        [eth] = account.views(ETH, D("2000"))
        assert eth.margin_ratio == D("0.052")
    finally:
        live.close()


def test_manual_and_run_on_the_same_mark_tick_liquidate_together(tmp_path: Path) -> None:
    # Two owners each hold an isolated 10x long 0.1 at 50,000 (margin 500, LP 45,180.72). One
    # mark update at 45,000 reaches both: one liquidation each, in the same call. Each keeps
    # 1,000 - 500 = 500 (the margin is lost; the realised loss and fee come out of it).
    live = Live(tmp_path / "same.db")
    try:
        for owner in ("manual", "run1"):
            live.futures.deposit(owner, D("1000"), T0)
            live.futures.set_leverage(owner, BTC, 10, T0 + HOUR)
        live.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "0.1", "50000", T0 + HOUR)
        fill_now(live, "run1", Side.BUY, "0.1", "50000", T0 + HOUR)

        drafts = live.futures.on_mark(BTC, D("45000"), D("0.0001"), T0 + 2 * HOUR)
        assert [d.kind for d in drafts] == ["liquidation", "liquidation"]
        assert {d.data["owner"] for d in drafts} == {"manual", "run1"}
        for owner in ("manual", "run1"):
            assert live.futures.account(owner).positions() == []
            assert abs(cash(live, owner) - D("500")) < D("1e-9")
    finally:
        live.close()


# --- 3. funding live ----------------------------------------------------------------------------


def test_hedge_legs_pay_and_receive_at_two_funding_times(tmp_path: Path) -> None:
    # 10,000 USDT, hedge mode, 10x isolated on BTC. LONG 1 at 50,000 (margin 5,000) and SHORT 0.5
    # at 50,000 (margin 2,500). Locked 7,500, free 2,500.
    # The last update before 08:00 has rate 0.0001 and mark 50,000.
    # 08:00: LONG pays 1 x 50,000 x 0.0001 = 5.00; SHORT receives 0.5 x 50,000 x 0.0001 = 2.50.
    #   The net event is -2.50.
    # Update at 08:01: rate 0.0002, mark 52,000. 16:00: LONG pays 1 x 52,000 x 0.0002 = 10.40;
    #   SHORT receives 0.5 x 52,000 x 0.0002 = 5.20. The net event is -5.20.
    # Margins: LONG 5,000 - 5 - 10.40 = 4,984.60; SHORT 2,500 + 2.50 + 5.20 = 2,507.70.
    # Total 10,000 - 5 + 2.5 - 10.4 + 5.2 = 9,992.30 (locked 7,492.30, free 2,500).
    # The ledger holds the four leg flows: -5, +2.5, -10.4, +5.2.
    live = Live(tmp_path / "hedge.db")
    try:
        live.futures.deposit("manual", D("10000"), T0)
        live.futures.set_position_mode("manual", PositionMode.HEDGE, T0 + HOUR)
        live.futures.set_leverage("manual", BTC, 10, T0 + HOUR)
        live.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "1", "50000", T0 + HOUR, position_side="LONG")
        fill_now(live, "manual", Side.SELL, "0.5", "50000", T0 + HOUR, position_side="SHORT")
        assert locked(live, "manual") == D("7500")

        assert live.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + 7 * HOUR) == []
        drafts = live.futures.on_mark(BTC, D("52000"), D("0.0002"), T0 + 8 * HOUR + MINUTE)
        assert [d.kind for d in drafts] == ["funding"]
        assert D(str(drafts[0].data["amount"])) == D("-2.5")
        assert live.futures.on_mark(BTC, D("52000"), D("0.0002"), T0 + 9 * HOUR) == []
        drafts = live.futures.on_mark(BTC, D("52000"), D("0.0002"), T0 + 16 * HOUR + MINUTE)
        assert [d.kind for d in drafts] == ["funding"]
        assert D(str(drafts[0].data["amount"])) == D("-5.2")

        account = live.futures.account("manual")
        flows = sorted(row.amount for row in account.ledger() if row.kind == "funding")
        assert flows == sorted([D("-5"), D("2.5"), D("-10.4"), D("5.2")])
        assert cash(live, "manual") == D("9992.3")
        assert locked(live, "manual") == D("7492.3")
        reconcile(live.futures, "manual")
    finally:
        live.close()


def test_funding_missed_while_down_is_charged_once_on_recovery(tmp_path: Path) -> None:
    # The hedge book of the test above, then the app is down across 08:00 and 16:00. On
    # recovery the rates and marks come from the public history: 08:00 (0.0001, 50,000) and
    # 16:00 (0.0002, 52,000). Each time is charged once: -2.50 and -5.20, the same as above
    # (total 9,992.30). A second restart must not charge them again.
    path = tmp_path / "down.db"
    first = Live(path)
    first.futures.deposit("manual", D("10000"), T0)
    first.futures.set_position_mode("manual", PositionMode.HEDGE, T0 + HOUR)
    first.futures.set_leverage("manual", BTC, 10, T0 + HOUR)
    first.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
    fill_now(first, "manual", Side.BUY, "1", "50000", T0 + HOUR, position_side="LONG")
    fill_now(first, "manual", Side.SELL, "0.5", "50000", T0 + HOUR, position_side="SHORT")
    first.close()

    rates = {T0 + 8 * HOUR: D("0.0001"), T0 + 16 * HOUR: D("0.0002")}
    marks = {T0 + 8 * HOUR: D("50000"), T0 + 16 * HOUR: D("52000")}

    def source(symbol: str, time: int) -> tuple[D, D] | None:
        return (rates[time], marks[time]) if time in rates else None

    second = Live(path, now=T0 + 17 * HOUR)
    try:
        drafts = second.futures.recover(T0 + 17 * HOUR, source)
        assert [D(str(d.data["amount"])) for d in drafts] == [D("-2.5"), D("-5.2")]
        assert cash(second, "manual") == D("9992.3")
    finally:
        second.close()

    third = Live(path, now=T0 + 18 * HOUR)
    try:
        assert third.futures.recover(T0 + 18 * HOUR, source) == []
        ledger = third.futures.account("manual").ledger()
        assert sum(1 for row in ledger if row.kind == "funding") == 4
        assert cash(third, "manual") == D("9992.3")
    finally:
        third.close()


# --- 4. agent B3 limits -------------------------------------------------------------------------


def _facts() -> Facts:
    return Facts(
        now=0,
        symbols=(BTC,),
        budget=D("1000"),
        position_value=D("0"),
        orders_last_hour=0,
        last_order_time=None,
        open_orders=0,
        last_price=D("100"),
        fresh=True,
    )


def _intent(leverage: str | None, distance: str | None) -> OrderIntent:
    return OrderIntent(
        symbol=BTC,
        side="BUY",
        order_type="MARKET",
        notional=D("5000"),
        price=None,
        futures=True,
        leverage=None if leverage is None else D(leverage),
        liquidation_distance_pct=None if distance is None else D(distance),
    )


def test_limit_boundaries_allow_equal_and_refuse_beyond() -> None:
    # The code's convention: max_leverage refuses only ABOVE the maximum, and the liquidation
    # distance refuses only BELOW the minimum. So 10x with max 10 and a distance of exactly 10
    # are allowed; 10.01x and 9.99% are refused.
    limits = Limits()
    assert check_order(limits, _intent("10", None), _facts()) is None
    refused = check_order(limits, _intent("10.01", None), _facts())
    assert refused is not None and refused.limit == "max_leverage"
    assert check_order(limits, _intent(None, "10"), _facts()) is None
    refused = check_order(limits, _intent(None, "9.99"), _facts())
    assert refused is not None and refused.limit == "max_liquidation_distance_pct"


async def test_leverage_equal_to_the_maximum_is_allowed(tmp_path: Path) -> None:
    # max_leverage 5, equity 1,000 at mark 100. Buying 50 leaves 50 x 100 / 1,000 = 5.0: equal,
    # so it goes through (its distance is 19.68% at 5x, above 10%).
    h, fut = await _open(tmp_path)
    try:
        agent_id = await _session(h, fut, limits={"max_leverage": 5})
        await h.agents.place(agent_id, _buy("50"))
        assert fut.service.account(f"agent:{agent_id}").positions()[0].size == D("50")
    finally:
        await _close(h, fut)


async def test_leverage_above_the_maximum_is_refused_and_journaled(tmp_path: Path) -> None:
    # max_leverage 5, equity 1,000 at mark 100. Buying 60 leaves 60 x 100 / 1,000 = 6.0, above 5:
    # refused as max_leverage before any other limit. The refusal is journaled as a decision.
    h, fut = await _open(tmp_path)
    try:
        agent_id = await _session(h, fut, limits={"max_leverage": 5})
        with pytest.raises(DomainError) as refused:
            await h.agents.place(agent_id, _buy("60"))
        assert refused.value.info.details["limit"] == "max_leverage"
        assert fut.service.account(f"agent:{agent_id}").positions() == []
        decisions = await h.agents.decisions(agent_id, 10, 0)
        assert any(d.refusals and d.refusals[0]["limit"] == "max_leverage" for d in decisions)
    finally:
        await _close(h, fut)


async def test_reduce_only_is_never_refused_by_the_futures_limits(tmp_path: Path) -> None:
    # Session at 5x: long 50 at 100 (distance 19.68%). The mark falls to 85: equity is
    # 1,000 - 750 = 250 and the leg is now much closer to its liquidation price. A reduce-only
    # sell of 50 at the bid 85 is not refused: it leaves no leverage or distance to check.
    # Realised -750; margin 1,000 back: the account ends at 1,000 - 750 = 250.
    h, fut = await _open(tmp_path)
    try:
        agent_id = await _session(h, fut, limits={"max_leverage": 5})
        await h.agents.place(agent_id, _buy("50"))
        h.clock.now += MINUTE
        await _book(fut, h.clock.now, "85")
        _mark(fut, "85", h.clock.now)
        sell = OrderRequest(SYMBOL, Side.SELL, OrderType.MARKET, quantity=D("50"), reduce_only=True)
        await h.agents.place(agent_id, sell)
        account = fut.service.account(f"agent:{agent_id}")
        assert account.positions() == []
        assert account.wallet.balance("USDT").total == D("250")
        decisions = await h.agents.decisions(agent_id, 10, 0)
        assert not any(d.refusals for d in decisions)
    finally:
        await _close(h, fut)


# --- 5. known gaps ------------------------------------------------------------------------------


async def test_a_futures_fill_is_journaled_for_the_session(tmp_path: Path) -> None:
    # A resting buy 50 at 99 on a session (ask 100, so it rests). Then the book's ask drops to 98:
    # the order fills at 99, and the session should record its own fill (and wake).
    h, fut = await _open(tmp_path)
    try:
        agent_id = await _session(h, fut, limits={"max_leverage": 5})
        req = OrderRequest(
            SYMBOL,
            Side.BUY,
            OrderType.LIMIT,
            quantity=D("50"),
            price=D("99"),
            time_in_force=TimeInForce.GTC,
        )
        await h.agents.place(agent_id, req)
        await fut.service.handle(
            OrderBook(SYMBOL, h.clock.now, _levels([("97", "1000")]), _levels([("98", "1000")]))
        )
        # A resting limit fills when a trade prints through it (F14): a sell print at 98, a
        # moment after the book.
        h.clock.now += 1_000
        await fut.service.handle(PublicTrade(SYMBOL, h.clock.now, D("98"), D("1"), Side.SELL, "t1"))
        account = fut.service.account(f"agent:{agent_id}")
        assert account.positions(), [(o.status, o.price) for o in account.open_orders()]
        events = await h.agents.events(agent_id)
        assert any("fill" in e.kind or "fill" in e.detail for e in events)
    finally:
        await _close(h, fut)


def test_live_liquidation_is_driven_by_the_mark_on_every_update(tmp_path: Path) -> None:
    # Probe for item 5: the live liquidation is checked on each mark update with high = low = the
    # mark (not a candle close). A mark of 45,180 is below the LP 45,180.72 of a 10x long 0.1 at
    # 50,000 (margin 500), so it liquidates on that tick.
    live = Live(tmp_path / "mark.db")
    try:
        live.futures.deposit("manual", D("1000"), T0)
        live.futures.set_leverage("manual", BTC, 10, T0 + HOUR)
        live.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
        fill_now(live, "manual", Side.BUY, "0.1", "50000", T0 + HOUR)
        drafts = live.futures.on_mark(BTC, D("45180"), D("0.0001"), T0 + 2 * HOUR)
        assert [d.kind for d in drafts] == ["liquidation"]
    finally:
        live.close()


def test_rest_and_mcp_can_start_a_futures_session_or_live_run() -> None:
    assert "market" in StartAgentIn.model_fields
    assert "market" in StartLiveIn.model_fields
    assert "market" in inspect.signature(AgentTools.start_agent).parameters


# --- 6. restart ---------------------------------------------------------------------------------


def test_restart_keeps_positions_resting_orders_and_one_liquidation(tmp_path: Path) -> None:
    # 10,000 USDT, 10x isolated. LONG 0.1 at 50,000: margin 500, free 9,500.
    # A resting BUY LIMIT 0.05 at 48,000 reserves 0.05 x 48,000 / 10 = 240: locked 740, free 9,260.
    # Restart: the order is still open and the 740 is still held.
    # Mark 45,000 (below LP 45,180.72): the leg is liquidated once. Realised = 0.1 x (45,180.72 -
    # 50,000) = -481.93 and fee 18.07 come out of the 500 margin, leaving 0. The resting order is
    # cancelled and its 240 comes back. Total 10,000 - 500 = 9,500; locked 0.
    # Restart again and repeat the mark 45,000: no second liquidation, total still 9,500.
    path = tmp_path / "restart.db"
    first = Live(path)
    first.futures.deposit("manual", D("10000"), T0)
    first.futures.set_leverage("manual", BTC, 10, T0 + HOUR)
    first.futures.on_mark(BTC, D("50000"), D("0.0001"), T0 + HOUR)
    fill_now(first, "manual", Side.BUY, "0.1", "50000", T0 + HOUR)
    resting = OrderRequest(
        BTC,
        Side.BUY,
        OrderType.LIMIT,
        quantity=D("0.05"),
        price=D("48000"),
        time_in_force=TimeInForce.GTC,
    )
    order = first.futures.place("manual", resting, D("50000"), T0 + HOUR)
    first.close()

    second = Live(path, now=T0 + 2 * HOUR)
    try:
        account = second.futures.account("manual")
        assert [o.order_id for o in account.open_orders()] == [order.order_id]
        assert locked(second, "manual") == D("740")
        assert [p.size for p in account.positions()] == [D("0.1")]
        drafts = second.futures.on_mark(BTC, D("45000"), D("0.0001"), T0 + 3 * HOUR)
        assert [d.kind for d in drafts] == ["liquidation"]
        assert account.order(order.order_id).status == OrderStatus.CANCELED
        assert cash(second, "manual") == D("9500")
        assert locked(second, "manual") == D("0")
    finally:
        second.close()

    third = Live(path, now=T0 + 4 * HOUR)
    try:
        assert third.futures.on_mark(BTC, D("45000"), D("0.0001"), T0 + 4 * HOUR) == []
        assert cash(third, "manual") == D("9500")
        assert feed_kinds(third.db).count("liquidation") == 1
        reconcile(third.futures, "manual")
    finally:
        third.close()


# --- agent harness helpers ----------------------------------------------------------------------


def _futures(h: Harness) -> FuturesLive:
    async def symbols() -> dict[str, Any]:
        return {SYMBOL: BTCUSDT}

    return FuturesLive(
        SqliteFuturesJournal(h.db),
        symbols,  # pyright: ignore[reportArgumentType]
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
    h.paper.wallets.futures.credit("USDT", D(credit))
    return h, fut


async def _close(h: Harness, fut: FuturesLive) -> None:
    await fut.close()
    await h.close()


def _levels(rows: list[tuple[str, str]]) -> tuple[tuple[D, D], ...]:
    return tuple((D(p), D(q)) for p, q in rows)


async def _book(fut: FuturesLive, t: int, price: str = "100") -> None:
    await fut.service.handle(
        OrderBook(SYMBOL, t, _levels([(price, "1000")]), _levels([(price, "1000")]))
    )


def _mark(fut: FuturesLive, price: str, t: int) -> None:
    fut.service.on_mark(MarkUpdate(SYMBOL, D(price), D("0"), t))


def _buy(quantity: str) -> OrderRequest:
    return OrderRequest(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D(quantity))


async def _session(h: Harness, fut: FuturesLive, limits: dict[str, Any] | None = None) -> str:
    """A futures session funded 1,000, at 5x, on a book and a mark of 100."""
    view = await h.agents.start(request(quote="1000", market="futures", limits=limits))
    agent_id = view.record.config.agent_id
    fut.service.set_leverage(f"agent:{agent_id}", SYMBOL, 5)
    await _book(fut, h.clock.now)
    _mark(fut, "100", h.clock.now)
    return agent_id
