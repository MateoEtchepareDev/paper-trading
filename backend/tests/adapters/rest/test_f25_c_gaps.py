"""F25 phase C gaps over REST, with the spot paper account and the live futures sharing one
wallet set, as the app wires them.

Hand numbers. The clock starts at T = 2026-01-01 00:00 UTC, a funding time (8 h grid). The book's
ask is 50,000 for 0.1 BTC. A market buy of 0.1 at 20x isolated: notional 5,000, margin 250, taker
fee 0.1% = 5.00. A 2,000 USDT transfer to futures, then the buy: the account takes the whole 2,000
(fund_free), pays the fee (1,995 cash), locks the margin (250), so free = 1,995 - 250 = 1,745.
At a mark of 50,000 the long is flat in P&L; at 51,000 it is 0.1 x 1,000 = 100.00 unrealised.
Funding at T + 8 h with rate 0.0001 and mark 50,000: -0.1 x 50,000 x 0.0001 = -0.50 (it pays).
The generic brackets (TABLE_A): 0-50,000 max 125x; 50,000-250,000 max 100x; from 250,000 max 50x."""

import asyncio
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from application import f25_live_support as fls
from application.f25_match_support import ScriptedStream
from application.f25_support import SYMBOLS, TABLE_A, book
from application.paper_support import Clock, book_event, make_book
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.brackets_file import load_brackets, save_brackets
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_brackets import BracketService
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import MarkUpdate
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Side
from papertrading.main import create_app

D = Decimal
SYMBOL = "BTCUSDT"
HOUR = 3_600_000
T = 1_767_225_600_000
AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}
LIVE = f"/api/futures/live/{SYMBOL}"
TRANSFER = {"asset": "USDT", "amount": "2000", "from": "spot", "to": "futures"}
MARKET_BUY = {
    "market": "futures",
    "symbol": SYMBOL,
    "side": "BUY",
    "type": "MARKET",
    "quantity": "0.1",
}
VALID_TIERS = [
    {"floor": "0", "cap": "50000", "max_leverage": 20, "mmr": "0.01"},
    {"floor": "50000", "cap": "250000", "max_leverage": 10, "mmr": "0.025"},
    {"floor": "250000", "cap": None, "max_leverage": 5, "mmr": "0.05"},
]


class NoFunding:
    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[Any]:
        return []

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Any]:
        return []


async def _symbols() -> dict[str, SymbolInfo]:
    return dict(SYMBOLS)


@dataclass
class Rig:
    paper: PaperBook
    live: FuturesLive
    stream: ScriptedStream
    clock: Clock
    http: httpx.AsyncClient
    data: Path


async def _rig(tmp_path: Path) -> Rig:
    clock = Clock(T)
    paper, _, _ = make_book(tmp_path / "paper.sqlite", clock, initial={"USDT": D("10000")})
    await paper.ensure_started()
    stream = ScriptedStream()
    brackets = book(TABLE_A)
    live = FuturesLive(
        SqliteFuturesJournal(Database(tmp_path / "futures.sqlite")),
        _symbols,
        lambda: brackets,
        lambda: stream,
        FakeMarkStream([]),
        NoFunding(),
        paper.wallets,
        clock,
    )
    await live.start()
    services = replace(
        make_services(tmp_path / "db.sqlite"),
        paper=paper,
        trading=Trading(paper),
        wallets=WalletService(paper, live),
        futures=live,
        brackets=BracketService(
            lambda: load_brackets(tmp_path), lambda data: save_brackets(tmp_path, data)
        ),
    )
    transport = httpx.ASGITransport(app=create_app(services))
    client = httpx.AsyncClient(transport=transport, base_url=BASE_URL)
    return Rig(paper, live, stream, clock, client, tmp_path)


def _book_after(rig: Rig, delay_s: float) -> asyncio.Task[None]:
    """The futures stream delivers its first book `delay_s` after the subscription."""

    async def deliver() -> None:
        await asyncio.sleep(delay_s)
        bids = ((D("49990"), D("1")),)
        asks = ((D("50000"), D("0.1")),)
        await rig.stream.queue.put(OrderBook(SYMBOL, rig.clock.now, bids, asks))

    return asyncio.create_task(deliver())


async def test_market_order_waits_for_the_first_futures_book(tmp_path: Path) -> None:
    # Before the fix the order was refused with no_market_data: the subscription was dropped
    # before the book arrived. Now it waits (up to 8 s) and fills at the ask: 0.1 at 50,000.
    rig = await _rig(tmp_path)
    feed = _book_after(rig, 0.2)
    async with rig.http:
        await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        await rig.http.put(LIVE, json={"leverage": 20})
        placed = await rig.http.post("/api/orders", json=MARKET_BUY)
    await feed
    assert placed.status_code == 200, placed.text
    [order] = placed.json()
    assert order["status"] == "FILLED"
    assert order["executed_qty"] == "0.1"
    assert rig.live.service.account("manual").positions(SYMBOL)[0].size == D("0.1")


async def test_transfer_then_leverage_keeps_the_futures_balance(tmp_path: Path) -> None:
    # The transfer credits the futures wallet (2,000). Before the fix the account summary read 0
    # free, because nothing moved the wallet's cash into the manual account. Flat: the summary
    # reads the wallet's 2,000 as available, with no margin and no P&L.
    rig = await _rig(tmp_path)
    async with rig.http:
        moved = await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        leveraged = await rig.http.put(LIVE, json={"leverage": 20})
        wallet = await rig.http.get("/api/wallet", params={"wallet": "futures"})
        account = await rig.http.get("/api/futures/account")
    assert moved.status_code == 200, moved.text
    assert leveraged.status_code == 200, leveraged.text
    assert {b["asset"]: b["free"] for b in wallet.json()} == {"USDT": "2000"}
    assert account.json() == {
        "asset": "USDT",
        "wallet_balance": "2000",
        "available": "2000",
        "margin_used": "0",
        "unrealised_pnl": "0",
        "margin_ratio": "0",
    }


async def test_account_summary_after_a_buy_and_a_mark_move(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    async with rig.http:
        await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        await rig.http.put(LIVE, json={"leverage": 20})
        rig.stream.queue.put_nowait(
            OrderBook(SYMBOL, T, ((D("49990"), D("1")),), ((D("50000"), D("0.1")),))
        )
        await asyncio.sleep(0.05)
        placed = await rig.http.post("/api/orders", json=MARKET_BUY)
        after_buy = await rig.http.get("/api/futures/account")
        rig.live.service.on_mark(MarkUpdate(SYMBOL, D("51000"), D("0"), T + HOUR))
        after_move = await rig.http.get("/api/futures/account")
        positions = await rig.http.get("/api/positions", params={"market": "futures"})
    assert placed.status_code == 200, placed.text
    # wallet 2,000 - fee 5.00 = 1,995; margin 250 locked; free 1,995 - 250 = 1,745.
    assert after_buy.json() == {
        "asset": "USDT",
        "wallet_balance": "1995",
        "available": "1745",
        "margin_used": "250",
        "unrealised_pnl": "0",
        "margin_ratio": after_buy.json()["margin_ratio"],
    }
    # At 51,000: unrealised 0.1 x 1,000 = 100.00. Wallet and available do not move with it.
    moved = after_move.json()
    assert moved["wallet_balance"] == "1995"
    assert moved["available"] == "1745"
    assert moved["unrealised_pnl"] == "100"
    [row] = positions.json()
    assert moved["margin_used"] == row["margin"]


async def test_live_settings_report_the_bracket_for_the_notional(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    async with rig.http:
        await rig.http.put(LIVE, json={"leverage": 20, "trigger_price_type": "MARK"})
        flat = await rig.http.get(LIVE)
        await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        rig.stream.queue.put_nowait(
            OrderBook(SYMBOL, T, ((D("49990"), D("1")),), ((D("50000"), D("0.1")),))
        )
        await rig.http.post("/api/orders", json=MARKET_BUY)
        rig.live.service.on_mark(MarkUpdate(SYMBOL, D("500000"), D("0"), T + HOUR))
        held = await rig.http.get(LIVE)
    assert flat.status_code == 200, flat.text
    # Flat: notional 0, so the first bracket (0 to 50,000) allows 125x.
    assert flat.json() == {
        "symbol": SYMBOL,
        "leverage": 20,
        "margin_mode": "ISOLATED",
        "position_mode": "ONE_WAY",
        "trigger_price_type": "MARK",
        "bracket_max_leverage": 125,
        "notional": "0",
    }
    # 0.1 at 500,000 is a notional of 50,000: the second bracket starts there and allows 100x.
    assert held.json()["notional"] == "50000"
    assert held.json()["bracket_max_leverage"] == 100


async def test_funding_history_and_mark_of_the_futures_account(tmp_path: Path) -> None:
    # Long 0.1 at 50,000 from T. The funding at T + 8 h (rate 0.0001, mark 50,000) pays
    # -0.1 x 50,000 x 0.0001 = -0.50. The mark route shows the mark and rate, and the next funding
    # time: T + 8 h when read at T + 1 h.
    rig = await _rig(tmp_path)
    async with rig.http:
        await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        await rig.http.put(LIVE, json={"leverage": 20})
        rig.stream.queue.put_nowait(
            OrderBook(SYMBOL, T, ((D("49990"), D("1")),), ((D("50000"), D("0.1")),))
        )
        await rig.http.post("/api/orders", json=MARKET_BUY)
        rig.live.service.on_mark(MarkUpdate(SYMBOL, D("50000"), D("0.0001"), T + HOUR))
        mark = await rig.http.get(f"/api/futures/mark/{SYMBOL}")
        rig.live.service.on_mark(MarkUpdate(SYMBOL, D("50000"), D("0.0001"), T + 8 * HOUR))
        funding = await rig.http.get("/api/futures/funding", params={"symbol": SYMBOL})
    assert mark.json() == {
        "symbol": SYMBOL,
        "mark": "50000",
        "index": None,
        "funding_rate": "0.0001",
        "next_funding_time": T + 8 * HOUR,
    }
    assert funding.json() == [
        {
            "time": T + 8 * HOUR,
            "symbol": SYMBOL,
            "rate": "0.0001",
            "mark": "50000",
            "amount": "-0.5",
        }
    ]


async def test_market_book_with_futures_reads_the_futures_stream(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    await rig.paper.live.handle(book_event(T, asks=[("50000", "1")], bids=[("49990", "1")]))
    feed = _book_after(rig, 0.2)
    async with rig.http:
        response = await rig.http.get(f"/api/markets/{SYMBOL}", params={"market": "futures"})
    await feed
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["bids"] == [["49990", "1"]]
    assert body["asks"] == [["50000", "0.1"]]


async def test_brackets_get_the_defaults_and_say_they_are_approximate(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    async with rig.http:
        unlisted = await rig.http.get("/api/futures/brackets/XYZUSDT")
        listed = await rig.http.get(f"/api/futures/brackets/{SYMBOL}")
        everything = await rig.http.get("/api/futures/brackets")
    # XYZUSDT has no table of its own: the generic default (0 to 50,000 at 20x, mmr 1%) applies.
    assert unlisted.json()["source"] == "generic"
    assert unlisted.json()["approximate"] is True
    assert unlisted.json()["tiers"][0] == {
        "floor": "0",
        "cap": "50000",
        "max_leverage": 20,
        "mmr": "0.01",
        "cum": "0",
    }
    assert listed.json()["source"] == "symbol"
    assert listed.json()["approximate"] is True
    symbols = everything.json()["symbols"]
    assert {s["symbol"] for s in symbols} >= {SYMBOL}
    assert all(s["approximate"] for s in symbols)


async def test_put_brackets_derives_cum_and_saves_the_file(tmp_path: Path) -> None:
    # cum: tier 1 = 0 + 50,000 x (0.025 - 0.01) = 750; tier 2 = 750 + 250,000 x 0.025 = 7,000.
    rig = await _rig(tmp_path)
    async with rig.http:
        saved = await rig.http.put(
            f"/api/futures/brackets/{SYMBOL}", json={"tiers": VALID_TIERS}, headers=AUTH
        )
        table = await rig.http.get(f"/api/futures/brackets/{SYMBOL}")
    assert saved.status_code == 200, saved.text
    assert [t["cum"] for t in saved.json()["tiers"]] == ["0", "750", "7000"]
    assert saved.json()["approximate"] is False
    assert table.json()["source"] == "symbol"
    saved_book = load_brackets(tmp_path)
    assert saved_book.table_for(SYMBOL).brackets[2].cum == D("7000")
    assert saved_book.table_for(SYMBOL).approximate is False


async def test_put_brackets_needs_the_admin_token(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    async with rig.http:
        refused = await rig.http.put(f"/api/futures/brackets/{SYMBOL}", json={"tiers": VALID_TIERS})
    assert refused.status_code == 401


async def test_put_brackets_refuses_each_bad_tier_at_its_field(tmp_path: Path) -> None:
    rig = await _rig(tmp_path)
    cases: list[tuple[str, list[dict[str, Any]], str]] = [
        # Tier 1 starts at 60,000, not at the cap 50,000 of tier 0: contiguous brackets.
        (
            "tiers[1].floor",
            [VALID_TIERS[0], {**VALID_TIERS[1], "floor": "60000"}, VALID_TIERS[2]],
            "",
        ),
        # An MMR of 1.2 is outside (0, 1).
        ("tiers[0].mmr", [{**VALID_TIERS[0], "mmr": "1.2"}, VALID_TIERS[1], VALID_TIERS[2]], ""),
        # Max leverage rises from 20 to 25: it must fall as the notional grows.
        (
            "tiers[1].max_leverage",
            [VALID_TIERS[0], {**VALID_TIERS[1], "max_leverage": 25}, VALID_TIERS[2]],
            "",
        ),
        # A given cum of 700 does not match the derived 750.
        ("tiers[1].cum", [VALID_TIERS[0], {**VALID_TIERS[1], "cum": "700"}, VALID_TIERS[2]], "750"),
        # The last tier must be open (cap null).
        ("tiers[2].cap", [VALID_TIERS[0], VALID_TIERS[1], {**VALID_TIERS[2], "cap": "300000"}], ""),
    ]
    async with rig.http:
        for location, tiers, expected_in_hint in cases:
            response = await rig.http.put(
                f"/api/futures/brackets/{SYMBOL}", json={"tiers": tiers}, headers=AUTH
            )
            assert response.status_code == 400, response.text
            error = response.json()["error"]
            assert error["details"]["location"] == location, error
            assert expected_in_hint in error["hint"] or expected_in_hint == "", error
    # Nothing was saved: the symbol still has the approximate default table.
    assert load_brackets(tmp_path).table_for(SYMBOL).approximate is True
    assert not (tmp_path / "futures_brackets.json").exists()


def test_funding_charges_are_rebuilt_from_the_journal(tmp_path: Path) -> None:
    # The same charge as the REST test (-0.1 x 50,000 x 0.0001 = -0.50), read again after a
    # restart: the history is rebuilt by replaying the journal, not kept in a side table.
    path = tmp_path / "journal.sqlite"
    futures = fls.live(fls.open_db(path))
    futures.deposit(fls.OWNER, D("10000"), T)
    futures.set_leverage(fls.OWNER, fls.SYMBOL, 20, T)
    fls.trade(futures, Side.BUY, "0.1", "50000", T)
    futures.on_mark(fls.SYMBOL, D("50000"), D("0.0001"), T + HOUR)
    futures.on_mark(fls.SYMBOL, D("50000"), D("0.0001"), T + 8 * HOUR)
    before = [(c.time, c.amount) for c in futures.fundings(fls.OWNER)]
    after = [(c.time, c.amount) for c in fls.live(fls.open_db(path)).fundings(fls.OWNER)]
    assert before == [(T + 8 * HOUR, D("-0.5"))]
    assert after == before


async def test_transfer_back_takes_only_the_available_cash(tmp_path: Path) -> None:
    # Spot 10,000 - 2,000 to futures = 8,000. A 0.2 BTC long at 50,000 and 20x isolated: notional
    # 10,000, margin 500 (locked), taker fee 0.1% = 10. The account holds 2,000 - 10 = 1,990 cash,
    # of which 500 is locked: free and available 1,490. Transferring 1,490 back succeeds
    # (spot 8,000 + 1,490 = 9,490); one more USDT is refused, since nothing is available.
    rig = await _rig(tmp_path)
    rig.stream.queue.put_nowait(
        OrderBook(SYMBOL, T, ((D("49990"), D("1")),), ((D("50000"), D("1")),))
    )
    async with rig.http:
        await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        await rig.http.put(LIVE, json={"leverage": 20})
        placed = await rig.http.post("/api/orders", json={**MARKET_BUY, "quantity": "0.2"})
        account = await rig.http.get("/api/futures/account")
        back = await rig.http.post(
            "/api/wallet/transfer",
            json={"asset": "USDT", "amount": "1490", "from": "futures", "to": "spot"},
        )
        spot = await rig.http.get("/api/wallet", params={"wallet": "spot"})
        too_much = await rig.http.post(
            "/api/wallet/transfer",
            json={"asset": "USDT", "amount": "1", "from": "futures", "to": "spot"},
        )
    assert placed.status_code == 200, placed.text
    assert account.json()["available"] == "1490"
    assert account.json()["margin_used"] == "500"
    assert back.status_code == 200, back.text
    assert {b["asset"]: b["free"] for b in spot.json()}["USDT"] == "9490"
    assert too_much.status_code == 400, too_much.text
    assert too_much.json()["error"]["code"] == "insufficient_balance"


async def test_a_market_order_after_the_stream_was_dropped_waits_for_a_fresh_book(
    tmp_path: Path,
) -> None:
    # Found in the web e2e: once the first order filled and nothing rested, the stream was
    # unsubscribed, but the old book and last price stayed, so a second market order did not wait
    # and sat on a stream nobody fed. Now a cold symbol is watched again and a book received after
    # the call started is awaited. Hand numbers: the first buy takes 0.1 at 50,000 (the old ask);
    # 60 s later the fresh book asks 50,100, so the second buy of 0.1 fills at 50,100, not 50,000.
    # Its notional is 0.1 x 50,100 = 5,010 and its taker fee 0.1% = 5.01.
    rig = await _rig(tmp_path)
    first = _book_after(rig, 0.2)
    async with rig.http:
        await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        await rig.http.put(LIVE, json={"leverage": 20})
        placed = await rig.http.post("/api/orders", json=MARKET_BUY)
        await first
        assert placed.json()[0]["status"] == "FILLED"
        assert rig.stream.subscribed == []  # nothing rests: the stream was released
        rig.clock.now += 60_000

        async def fresh() -> None:
            await asyncio.sleep(0.3)
            bids = ((D("50090"), D("1")),)
            asks = ((D("50100"), D("0.1")),)
            await rig.stream.queue.put(OrderBook(SYMBOL, rig.clock.now, bids, asks))

        feed = asyncio.create_task(fresh())
        second = await rig.http.post("/api/orders", json=MARKET_BUY)
        await feed
    [order] = second.json()
    assert order["status"] == "FILLED", second.text
    assert D(order["cummulative_quote_qty"]) == D("5010")


async def test_a_position_shows_before_its_first_mark_update(tmp_path: Path) -> None:
    # No mark update has arrived (the mark stream is empty), and no trade printed: the long of 0.1
    # bought at 50,000 is valued at its entry price, so it shows with 0 unrealised P&L instead of
    # being hidden until the first mark.
    rig = await _rig(tmp_path)
    feed = _book_after(rig, 0.2)
    async with rig.http:
        await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        await rig.http.put(LIVE, json={"leverage": 20})
        await rig.http.post("/api/orders", json=MARKET_BUY)
        await feed
        listed = await rig.http.get("/api/positions", params={"market": "futures"})
    [row] = listed.json()
    assert D(row["size"]) == D("0.1")
    assert D(row["entry_price"]) == D("50000")
    assert D(row["mark_price"]) == D("50000")
    assert D(row["unrealized_usdt"]) == D("0")


async def test_a_post_only_buy_rests_below_the_ask_and_is_refused_at_the_ask(
    tmp_path: Path,
) -> None:
    # The LIMIT_MAKER takes no time_in_force (as spot), so it is not refused for one. Hand numbers:
    # the ask is 50,000. A post-only buy of 0.01 at 49,000 is below it, so it rests (notional 490,
    # initial margin 24.50 at 20x). The same buy at 50,000 would take the ask: refused with
    # Binance's text, and nothing rests for it.
    rig = await _rig(tmp_path)
    feed = _book_after(rig, 0.2)
    post_only = {**MARKET_BUY, "type": "LIMIT_MAKER", "quantity": "0.01", "price": "49000"}
    async with rig.http:
        await rig.http.post("/api/wallet/transfer", json=TRANSFER)
        await rig.http.put(LIVE, json={"leverage": 20})
        resting = await rig.http.post("/api/orders", json=post_only)
        await feed
        refused = await rig.http.post("/api/orders", json={**post_only, "price": "50000"})
        open_orders = await rig.http.get("/api/orders", params={"market": "futures"})
    assert resting.status_code == 200, resting.text
    assert resting.json()[0]["status"] == "NEW"
    assert refused.status_code == 400, refused.text
    assert "Order would immediately match and take." in refused.text
    assert [o["price"] for o in open_orders.json()] == ["49000"]
