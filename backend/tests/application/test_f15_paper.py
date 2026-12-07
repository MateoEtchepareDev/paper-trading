"""F15 application: the paper account through Trading and WalletService, on a queue stream that
only delivers the events the test pushes. Covers AC1 (fills, ledger reconciliation), AC2 (sizes),
AC4 (restart and a failing save) and AC5 (wallets)."""

from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

import pytest

from application.paper_support import Clock, FailingStore, QueueStream, book_event, make_book, trade
from papertrading.application.paper_book import PaperBook
from papertrading.application.trading import PlaceArgs, Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.models import OrderSource, OrderStatus, OrderType, Side, TimeInForce

D = Decimal
FEES = {"BTCUSDT": FeeSchedule(maker=D("0.001"), taker=D("0.001"))}


Started = tuple[PaperBook, FailingStore, QueueStream, Trading, WalletService]


async def started(path: Path, clock: Clock, fail_on: int | None = None) -> Started:
    book, store, feed = make_book(path, clock, fees=FEES, fail_on=fail_on)
    await book.ensure_started()
    return book, store, feed, Trading(book), WalletService(book)


def assert_reconciled(book: PaperBook, store: FailingStore) -> None:
    sums: dict[tuple[str, str], list[Decimal]] = {}
    for row in store.ledger(None, 100_000, 0):
        pair = sums.setdefault((row.wallet, row.asset), [D("0"), D("0")])
        pair[0] += row.free_delta
        pair[1] += row.locked_delta
    for balance in book.balances():
        assert sums.get((balance.wallet, balance.asset), [D("0"), D("0")]) == [
            balance.free,
            balance.locked,
        ], balance
    assert all(
        (w, a) in {(b.wallet, b.asset) for b in book.balances()} or v == [D("0"), D("0")]
        for (w, a), v in sums.items()
    )


async def closed(book: PaperBook) -> None:
    await book.close()


def market_buy(**extra: object) -> PlaceArgs:
    base = {"symbol": "BTCUSDT", "side": Side.BUY, "type": OrderType.MARKET}
    base.update(extra)
    return PlaceArgs(**base)  # type: ignore[arg-type]


async def test_market_buy_by_quote_fills_the_asks_and_reconciles(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    (order,) = await trading.place(market_buy(quote=D("50"), source=OrderSource.LLM))
    assert order.status is OrderStatus.FILLED
    assert order.source is OrderSource.LLM
    fills = trading.fills_of(order.order_id)
    assert [(f.price, f.qty) for f in fills] == [(D("100"), D("0.5"))]
    assert book.wallets.spot.balance("USDT").free == D("9950")
    assert book.wallets.spot.balance("BTC").free == D("0.4995")
    assert_reconciled(book, store)
    await closed(book)


async def test_a_resting_limit_fills_on_trades_and_each_fill_is_saved(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    (order,) = await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=D("1"),
            price=D("95"),
            tif=TimeInForce.GTC,
        )
    )
    assert order.status is OrderStatus.NEW
    assert book.live.triggered_ids() == frozenset()
    clock.now = 1001
    await book.live.handle(trade(1001, "94", "0.4", tid="t1"))
    assert order.status is OrderStatus.PARTIALLY_FILLED
    clock.now = 1002
    await book.live.handle(trade(1002, "94", "1", tid="t2"))
    assert order.status is OrderStatus.FILLED
    assert [f.qty for f in trading.fills_of(order.order_id)] == [D("0.4"), D("0.6")]
    assert {f.price for f in trading.fills_of(order.order_id)} == {D("95")}
    assert len(await trading.fills("BTCUSDT", 50, 0)) == 2
    assert_reconciled(book, store)
    await closed(book)


async def test_an_oco_fills_one_leg_and_expires_the_other(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(market_buy(quantity=D("1")))
    legs = await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.SELL,
            quantity=D("0.5"),
            take_profit=D("120"),
            stop=D("90"),
        )
    )
    assert len(legs) == 2
    clock.now = 1005
    await book.live.handle(trade(1005, "121", "1", Side.BUY, tid="up"))
    statuses = {o.type: o.status for o in (await trading.orders("history", "BTCUSDT", 50, 0))}
    assert statuses[OrderType.LIMIT_MAKER] is OrderStatus.FILLED
    assert statuses[OrderType.STOP_LOSS] is OrderStatus.EXPIRED
    assert await trading.orders("open", "BTCUSDT", 50, 0) == []
    assert_reconciled(book, store)
    await closed(book)


async def test_a_stop_limit_triggers_on_a_trade_and_fills_at_the_bid(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(market_buy(quantity=D("1")))
    (stop,) = await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS_LIMIT,
            quantity=D("0.5"),
            stop=D("90"),
            price=D("89"),
            tif=TimeInForce.GTC,
        )
    )
    clock.now = 1002
    await book.live.handle(trade(1002, "89.5", "0.1", tid="down"))
    assert stop.status is OrderStatus.FILLED
    assert trading.fills_of(stop.order_id)[0].price == D("99")
    assert_reconciled(book, store)
    await closed(book)


async def test_a_percent_sell_uses_the_free_base_balance(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(market_buy(quantity=D("1")))
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    (sell,) = await trading.place(
        PlaceArgs(symbol="BTCUSDT", side=Side.SELL, type=OrderType.MARKET, percent=D("50"))
    )
    assert sell.orig_qty == D("0.4995")
    assert sell.status is OrderStatus.FILLED
    assert_reconciled(book, store)
    await closed(book)


async def test_restart_restores_balances_orders_and_fills_and_matching_resumes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "db.sqlite"
    clock = Clock(1000)
    book, _, _, trading, _ = await started(path, clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=D("1"),
            price=D("95"),
            tif=TimeInForce.GTC,
        )
    )
    clock.now = 1001
    await book.live.handle(trade(1001, "94", "0.4", tid="t1"))
    before = book.account.state()
    balances_before = book.balances()
    await closed(book)

    clock2 = Clock(5000)
    reopened, store2, _, trading2, _ = await started(path, clock2)
    assert reopened.account.state() == before
    assert reopened.balances() == balances_before
    events = store2.events()
    assert [e.kind for e in events] == ["matching_paused"]
    assert events[0].detail == "from 1001 to 5000"
    paused = [r for r in store2.ledger(None, 100, 0) if r.kind == "matching_paused"]
    assert [(r.time, r.note) for r in paused] == [(5000, "from 1001 to 5000")]
    assert len(reopened.account.fills()) == 1  # nothing fills in the gap

    await reopened.live.handle(book_event(5001, asks=[("94", "0.3")], bids=[("93", "1")]))
    (order,) = await trading2.orders("open", "BTCUSDT", 50, 0)
    assert order.executed_qty == D("0.7")
    assert_reconciled(reopened, store2)
    await closed(reopened)


async def test_a_failed_save_leaves_memory_equal_to_the_database(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    (order,) = await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=D("1"),
            price=D("95"),
            tif=TimeInForce.GTC,
        )
    )
    oid = order.order_id
    store.fail_on = store.commits + 1
    clock.now = 1001
    with pytest.raises(OSError):
        await book.live.handle(trade(1001, "94", "1", tid="t1"))

    assert book.account.order(oid).status is OrderStatus.NEW
    assert trading.fills_of(oid) == []
    assert book.account.state() == store.load().account
    assert [(b.wallet, b.asset, b.free, b.locked) for b in book.balances()] == [
        (r.wallet, r.asset, r.free, r.locked) for r in store.load().balances
    ]

    store.fail_on = None
    await book.live.handle(trade(1002, "94", "1", tid="t1"))
    assert book.account.order(oid).status is OrderStatus.FILLED
    assert_reconciled(book, store)
    await closed(book)


async def test_a_failed_wallet_save_is_rolled_back_too(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, _, wallets = await started(tmp_path / "db.sqlite", clock)
    store.fail_on = store.commits + 1
    with pytest.raises(OSError):
        await wallets.top_up("USDT", D("500"))
    assert book.wallets.spot.balance("USDT").free == D("10000")
    await closed(book)


async def test_a_transfer_moves_free_funds_only_and_is_in_the_ledger(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, wallets = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=D("1"),
            price=D("95"),
            tif=TimeInForce.GTC,
        )
    )
    with pytest.raises(DomainError) as caught:
        # 95 USDT is locked by the resting buy, so only 9905 is free.
        await wallets.transfer("USDT", D("9950"), WalletKind.SPOT, WalletKind.FUTURES)
    assert caught.value.info.code == "insufficient_balance"
    await wallets.transfer("USDT", D("100"), WalletKind.SPOT, WalletKind.FUTURES)
    assert book.wallets.futures.balance("USDT").free == D("100")
    kinds = [r.kind for r in await wallets.ledger(None, 50, 0)]
    assert "transfer" in kinds
    assert_reconciled(book, store)
    await closed(book)


async def test_top_up_and_reset_cancel_open_orders_and_are_in_the_ledger(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, wallets = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await wallets.top_up("USDT", D("500"))
    assert book.wallets.spot.balance("USDT").free == D("10500")
    await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=D("1"),
            price=D("95"),
            tif=TimeInForce.GTC,
        )
    )
    await wallets.reset({"USDT": D("1000")})
    assert book.account.open_orders() == []
    assert book.wallets.spot.balance("USDT").free == D("1000")
    assert book.wallets.spot.balance("USDT").locked == D("0")
    reasons = {r.kind for r in await wallets.ledger(None, 50, 0)}
    assert {"top_up", "release", "reset"} <= reasons
    assert_reconciled(book, store)
    await closed(book)


async def test_a_trailing_stop_follows_the_high_and_sells_on_the_pullback(tmp_path: Path) -> None:
    clock = Clock(1000)
    book, store, _, trading, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(market_buy(quantity=D("1")))
    (trail,) = await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS,
            quantity=D("0.5"),
            stop=D("105"),
            trailing_bips=500,
        )
    )
    for t, price in ((1001, "105"), (1002, "110"), (1003, "104")):
        clock.now = t
        await book.live.handle(book_event(t, asks=[("100", "1")], bids=[("99", "1")]))
        await book.live.handle(trade(t, price, "1", tid=f"p{t}"))
    assert book.account.order(trail.order_id).status is OrderStatus.FILLED
    assert trading.fills_of(trail.order_id)[0].price == D("99")
    assert_reconciled(book, store)
    await closed(book)


async def test_a_restart_keeps_an_activated_trailing_stop_and_its_peak(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    clock = Clock(1000)
    book, _, _, trading, _ = await started(path, clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(market_buy(quantity=D("1")))
    (trail,) = await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS,
            quantity=D("0.5"),
            stop=D("105"),
            trailing_bips=500,
        )
    )
    clock.now = 1001
    await book.live.handle(trade(1001, "105", "1", tid="p1"))
    clock.now = 1002
    await book.live.handle(trade(1002, "110", "1", tid="p2"))
    await closed(book)

    # Restart after 98 s: a matching_paused gap, and the trailing stop must not fire inside it.
    clock2 = Clock(1100)
    reopened, store2, _, trading2, _ = await started(path, clock2)
    assert len(reopened.account.fills()) == 1  # the market buy only: nothing fills in the gap
    assert [(e.kind, e.detail) for e in store2.events()] == [
        ("matching_paused", "from 1002 to 1100")
    ]
    assert reopened.account.order(trail.order_id).status is OrderStatus.NEW
    assert [f.order_id for f in reopened.account.fills()] == [1]

    # The peak was 110, so the level is 104.5. 107 is above it (no sale) and must keep the peak.
    await reopened.live.handle(book_event(1101, asks=[("100", "1")], bids=[("104", "1")]))
    clock2.now = 1102
    await reopened.live.handle(trade(1102, "107", "1", tid="p3"))
    assert reopened.account.order(trail.order_id).status is OrderStatus.NEW
    clock2.now = 1103
    await reopened.live.handle(trade(1103, "104", "1", tid="p4"))
    assert reopened.account.order(trail.order_id).status is OrderStatus.FILLED
    assert trading2.fills_of(trail.order_id)[0].price == D("104")
    assert_reconciled(reopened, store2)
    await closed(reopened)


async def test_a_restart_does_not_fill_the_same_crossed_liquidity_again(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    clock = Clock(1000)
    book, _, _, trading, _ = await started(path, clock)
    await book.live.handle(book_event(1000, asks=[("100", "0.4")], bids=[("99", "1")]))
    await trading.place(
        PlaceArgs(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=D("1"),
            price=D("100"),
            tif=TimeInForce.GTC,
        )
    )
    await closed(book)

    clock2 = Clock(1001)
    reopened, store2, _, trading2, _ = await started(path, clock2)
    (order,) = await trading2.orders("open", "BTCUSDT", 50, 0)
    assert order.executed_qty == D("0.4")
    # The same book is delivered again after the restart: the 0.4 already taken is not taken again.
    await reopened.live.handle(book_event(1002, asks=[("100", "0.4")], bids=[("99", "1")]))
    assert reopened.account.order(order.order_id).executed_qty == D("0.4")
    assert_reconciled(reopened, store2)
    await closed(reopened)


async def test_the_realized_pnl_note_is_rounded_to_eight_decimals_and_the_amount_is_exact(
    tmp_path: Path,
) -> None:
    from papertrading.domain.errors import fmt_decimal
    from papertrading.domain.exchange.positions import realized_by_quote

    clock = Clock(1000)
    book, store, _, trading, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")]))
    await trading.place(market_buy(quantity=D("1")))
    await book.live.handle(book_event(1001, asks=[("103", "1")], bids=[("103", "1")]))
    await trading.place(
        PlaceArgs(symbol="BTCUSDT", side=Side.SELL, type=OrderType.MARKET, quantity=D("0.333"))
    )
    exact = realized_by_quote(book.account.fills(), book.symbols)["USDT"]
    assert exact != exact.quantize(D("0.00000001")), "the exact amount has more than 8 decimals"
    (note,) = [
        row.note
        for row in store.ledger(None, 100_000, 0)
        if row.kind == "realized_pnl" and row.asset == "USDT"
    ]
    assert note is not None
    assert note == fmt_decimal(exact.quantize(D("0.00000001"), rounding=ROUND_HALF_EVEN))
    assert "." not in note or len(note.split(".")[1]) <= 8
    await closed(book)
