"""F25 B1: live futures fills through the book matcher. Every number is worked by hand in the
comments. The offline book is scripted; the futures account is journaled in a database file."""

import asyncio
from decimal import Decimal
from pathlib import Path

from application.f25_match_support import OWNER, SYMBOL, T0, Rig, feed_book, feed_trade
from papertrading.application.ports import MarkUpdate
from papertrading.domain.models import (
    Order,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

D = Decimal
HOUR = 3_600_000


def request(side: Side, kind: OrderType, qty: str, **extra: object) -> OrderRequest:
    return OrderRequest(
        symbol=SYMBOL,
        side=side,
        type=kind,
        quantity=D(qty),
        **extra,  # type: ignore[arg-type]
    )


async def place(rig: Rig, req: OrderRequest) -> Order:
    rig.clock.now = rig.clock.now + 1
    return await rig.service.place(OWNER, req)


def test_a_market_order_walks_three_levels_with_fees(tmp_path: Path) -> None:
    # 10,000 USDT, 10x isolated, taker fee 0.1%. Ask levels 50,000 x 0.1, 50,010 x 0.2 and
    # 50,020 x 0.3. A market buy of 0.5 takes 0.1 @ 50,000, 0.2 @ 50,010 and 0.2 @ 50,020.
    #   notional 5,000 + 10,002 + 10,004 = 25,006; fees 5.00 + 10.002 + 10.004 = 25.006.
    #   initial margin notional/10 per fill: 500 + 1,000.2 + 1,000.4 = 2,500.6, all locked.
    #   the order's own lock (0.5 x 50,000 / 10 = 2,500) is released fill by fill, so no excess.
    # free = 10,000 - 2,500.6 - 25.006 = 7,474.394; locked 2,500.6; entry 25,006 / 0.5 = 50,012.
    rig = Rig(tmp_path / "m.db")
    rig.futures.deposit(OWNER, D("10000"), T0)
    rig.futures.set_leverage(OWNER, SYMBOL, 10, T0)

    async def scenario() -> None:
        rig.service.attach(OWNER)
        await feed_book(
            rig, T0 + 1, [("49990", "1")], [("50000", "0.1"), ("50010", "0.2"), ("50020", "0.3")]
        )
        order = await place(rig, request(Side.BUY, OrderType.MARKET, "0.5"))
        assert order.status is OrderStatus.FILLED

    asyncio.run(scenario())
    account = rig.futures.account(OWNER)
    fills = account.fills()
    assert [str(f.price) for f in fills] == ["50000", "50010", "50020"]
    assert [f.qty for f in fills] == [D("0.1"), D("0.2"), D("0.2")]
    assert sum(f.commission for f in fills) == D("25.006")
    assert account.wallet.balance("USDT").locked == D("2500.6")
    assert account.wallet.balance("USDT").free == D("7474.394")
    position = account.positions(SYMBOL)[0]
    assert position.size == D("0.5")
    assert position.entry_price == D("50012")
    assert account.history()[0].executed_qty == D("0.5")
    rig.db.close()


def test_a_resting_limit_fills_when_a_trade_passes_through_it(tmp_path: Path) -> None:
    # 10,000 USDT, 10x isolated, maker fee 0.1%. A buy limit 49,900 for 0.2 rests: the best ask
    # is 50,000, so it does not cross. Its lock is 0.2 x 49,900 / 10 = 998.
    # A sell trade at 49,800 for 0.5 passes through the limit: it fills 0.2 at the limit price.
    #   fee 0.1% x 0.2 x 49,900 = 9.98; margin 998 moves from the order lock to the position.
    # free = 10,000 - 998 - 9.98 = 8,992.02; locked 998.
    rig = Rig(tmp_path / "l.db")
    rig.futures.deposit(OWNER, D("10000"), T0)
    rig.futures.set_leverage(OWNER, SYMBOL, 10, T0)

    async def scenario() -> Order:
        rig.service.attach(OWNER)
        await feed_book(rig, T0 + 1, [("49990", "1")], [("50000", "1")])
        order = await place(
            rig,
            request(
                Side.BUY,
                OrderType.LIMIT,
                "0.2",
                price=D("49900"),
                time_in_force=TimeInForce.GTC,
            ),
        )
        assert order.status is OrderStatus.NEW
        await feed_trade(rig, T0 + 100, "49800", "0.5", "t1")
        return order

    order = asyncio.run(scenario())
    account = rig.futures.account(OWNER)
    filled = account.order(order.order_id)
    assert filled.status is OrderStatus.FILLED
    fill = account.fills()[-1]
    assert (fill.price, fill.qty, fill.is_maker) == (D("49900"), D("0.2"), True)
    assert account.wallet.balance("USDT").free == D("8992.02")
    assert account.wallet.balance("USDT").locked == D("998")
    rig.db.close()


def test_a_mark_stop_fires_on_the_mark_and_not_on_the_last_trade(tmp_path: Path) -> None:
    # The account trades on the MARK trigger. A long 0.1 at 50,000 (10x, taker fee 0.1%: fee
    # 5.00, margin 500). A stop-loss sell for 0.1 at stop 48,000 rests.
    # A trade at 47,900 does not fire it (the trigger is MARK). A mark of 47,900 does: the stop
    # walks the bid 47,900 x 1 and fills 0.1 there as a taker, fee 4.79, realised
    # (47,900 - 50,000) x 0.1 = -210, and the 500 margin is released.
    # free = 10,000 - 5 - 500 (after the buy) = 9,495, then 9,495 + 500 - 210 - 4.79 = 9,780.21.
    rig = Rig(tmp_path / "s.db", trigger="MARK")
    rig.futures.deposit(OWNER, D("10000"), T0)
    rig.futures.set_leverage(OWNER, SYMBOL, 10, T0)

    async def scenario() -> Order:
        rig.service.attach(OWNER)
        await feed_book(rig, T0 + 1, [("49990", "1")], [("50000", "0.1")])
        await place(rig, request(Side.BUY, OrderType.MARKET, "0.1"))
        await feed_book(rig, T0 + 2, [("47900", "1")], [("47910", "1")])
        stop = await place(
            rig,
            request(Side.SELL, OrderType.STOP_LOSS, "0.1", stop_price=D("48000")),
        )
        await feed_trade(rig, T0 + 3, "47900", "0.1", "t2")
        assert rig.futures.account(OWNER).order(stop.order_id).status is OrderStatus.NEW
        await feed_book(rig, T0 + 4, [("47900", "1")], [("47910", "1")])
        rig.service.on_mark(_mark(T0 + 5, "47900"))
        return stop

    stop = asyncio.run(scenario())
    account = rig.futures.account(OWNER)
    assert account.order(stop.order_id).status is OrderStatus.FILLED
    assert account.wallet.balance("USDT").free == D("9780.21")
    assert account.wallet.balance("USDT").locked == D("0")
    assert account.positions(SYMBOL) == []
    rig.db.close()


def _mark(t: int, price: str) -> MarkUpdate:
    return MarkUpdate(SYMBOL, D(price), D("0"), t)
