"""F26 A2 live futures: attached and position take profit and stop, GTD, and the trailing -2021,
on the book matcher and the journal (F25 Rig). Every number is worked by hand.

Fees are 0.1% (taker and maker). The owner has 10,000 USDT at 10x isolated.
- A buy limit 1 @ 100 rests (the ask is 101). A sell trade at 99 passes through it: it fills at
  100, fee 0.1, the margin 10 moves into the leg. Its attached take profit (SELL 120) and stop
  (SELL 90) are placed then, and the journal keeps them across a restart.
- After the restart a sell trade at 121 fires the take profit at the best bid, 120: P&L +20,
  exit fee 0.12. The stop is cancelled. The margin comes back, so the total is
  10,000 - 0.1 (entry fee) + 20 - 0.12 (exit fee) = 10,019.78.
"""

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest

from application.f25_match_support import OWNER, SYMBOL, T0, Rig, feed_book, feed_trade
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.futures import PositionSide
from papertrading.domain.models import OrderRequest, OrderStatus, OrderType, Side, TimeInForce

D = Decimal
HOUR = 3_600_000
TP_CLOSE = OrderType.TAKE_PROFIT_MARKET
SL_CLOSE = OrderType.STOP_MARKET


def start(path: Path, now: int = T0) -> Rig:
    rig = Rig(path, now=now)
    rig.service.attach(OWNER)
    return rig


def fund(rig: Rig) -> None:
    rig.futures.deposit(OWNER, D("10000"), T0)
    rig.futures.set_leverage(OWNER, SYMBOL, 10, T0)


async def place(rig: Rig, req: OrderRequest, t: int):  # type: ignore[no-untyped-def]
    rig.clock.now = t
    return await rig.service.place(OWNER, req)


def buy_limit(price: str, **extra: object) -> OrderRequest:
    fields: dict[str, object] = {"time_in_force": TimeInForce.GTC, **extra}
    return OrderRequest(
        symbol=SYMBOL,
        side=Side.BUY,
        type=OrderType.LIMIT,
        quantity=D("1"),
        price=D(price),
        **fields,  # type: ignore[arg-type]
    )


def test_attached_tp_and_sl_survive_a_restart_and_the_take_profit_cancels_the_stop(
    tmp_path: Path,
) -> None:
    path = tmp_path / "a2.db"
    rig = start(path)
    fund(rig)

    async def first() -> None:
        await feed_book(rig, T0 + 1, [("99", "1")], [("101", "1")])
        entry = await place(
            rig,
            buy_limit(
                "100",
                attached_take_profit=D("120"),
                attached_stop_loss=D("90"),
            ),
            T0 + 2,
        )
        assert entry.status is OrderStatus.NEW
        await feed_trade(rig, T0 + 3, "99", "1", "t1")
        assert entry.status is OrderStatus.FILLED

    asyncio.run(first())
    rig.db.close()

    # Restart: the journal rebuilds the leg and the two attached orders.
    again = start(path, now=T0 + 10)

    async def second() -> None:
        opened = again.service.account(OWNER).open_orders(SYMBOL)
        assert [o.type for o in opened] == [TP_CLOSE, SL_CLOSE]
        tp, sl = opened
        assert (tp.stop_price, sl.stop_price) == (D("120"), D("90"))
        assert tp.close_position and sl.close_position and not tp.reduce_only
        assert tp.link_id == sl.order_id
        await feed_book(again, T0 + 11, [("120", "5")], [("121", "5")])
        await feed_trade(again, T0 + 12, "121", "1", "t2")
        assert tp.status is OrderStatus.FILLED
        assert sl.status is OrderStatus.CANCELED

    asyncio.run(second())
    account = again.futures.account(OWNER)
    assert account.positions(SYMBOL) == []
    # The entry paid a maker fee of 0.1; the take profit gains 20 and pays 0.12 (0.1% of 120).
    assert account.wallet.balance("USDT").total == D("10019.78")
    again.db.close()


def test_trailing_stop_with_a_crossed_activation_is_refused_with_2021(tmp_path: Path) -> None:
    rig = start(tmp_path / "trail.db")
    fund(rig)

    async def scenario() -> None:
        await feed_book(rig, T0 + 1, [("99", "5")], [("101", "5")])
        await feed_trade(rig, T0 + 2, "100", "0.1", "t1", Side.BUY)
        crossed = OrderRequest(
            symbol=SYMBOL,
            side=Side.SELL,
            type=OrderType.STOP_MARKET,
            quantity=D("1"),
            stop_price=D("100"),
            trailing_delta=10,
        )
        with pytest.raises(DomainError) as exc:
            await place(rig, crossed, T0 + 3)
        assert exc.value.info.binance_code == -2021
        assert exc.value.info.message == "Order would immediately trigger."

        above = OrderRequest(
            symbol=SYMBOL,
            side=Side.SELL,
            type=OrderType.STOP_MARKET,
            quantity=D("1"),
            stop_price=D("101"),
            trailing_delta=10,
        )
        placed = await place(rig, above, T0 + 4)
        assert placed.status is OrderStatus.NEW

    asyncio.run(scenario())
    rig.db.close()


def test_good_till_date_expires_on_the_tick_at_its_time_and_stays_expired_after_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "gtd.db"
    rig = start(path)
    fund(rig)

    async def first() -> None:
        await feed_book(rig, T0 + 1, [("89", "5")], [("91", "5")])
        # Limit buy 1 @ 90 resting (lock 9). Good till T0 + 1 h + 999 ms: 1 h after T0.
        order = await place(
            rig,
            buy_limit("90", time_in_force=TimeInForce.GTD, good_till_date=T0 + HOUR + 999),
            T0 + 2,
        )
        assert order.good_till_date == T0 + HOUR
        assert order.status is OrderStatus.NEW
        assert rig.service.account(OWNER).wallet.balance("USDT").locked == D("9")
        rig.clock.now = T0 + HOUR - 1
        await rig.matching.tick()
        assert order.status is OrderStatus.NEW
        rig.clock.now = T0 + HOUR
        await rig.matching.tick()
        assert order.status is OrderStatus.EXPIRED

    asyncio.run(first())
    rig.db.close()

    again = start(path, now=T0 + 2 * HOUR)
    account = again.futures.account(OWNER)
    [order] = account.history()
    assert order.status is OrderStatus.EXPIRED
    assert account.wallet.balance("USDT").locked == D("0")
    assert account.wallet.balance("USDT").total == D("10000")
    again.db.close()


def test_position_tp_and_sl_are_placed_at_once_and_survive_a_restart(tmp_path: Path) -> None:
    # Long 1 at 100 (taker fee 0.1). A position TP 120 and SL 90 are set at once.
    # After the restart a trade at 89 fires the stop; the book's best bid is 90, so it sells at
    # 90 (fee 0.09). P&L -10. Total 10,000 - 0.1 - 10 - 0.09 = 9,989.81. The TP is cancelled.
    path = tmp_path / "pos.db"
    rig = start(path)
    fund(rig)

    async def first() -> None:
        await feed_book(rig, T0 + 1, [("99", "5")], [("100", "5")])
        await place(
            rig,
            OrderRequest(symbol=SYMBOL, side=Side.BUY, type=OrderType.MARKET, quantity=D("1")),
            T0 + 2,
        )
        rig.clock.now = T0 + 3
        orders = rig.service.set_position_stops(OWNER, SYMBOL, PositionSide.BOTH, D("120"), D("90"))
        assert [o.type for o in orders] == [TP_CLOSE, SL_CLOSE]

    asyncio.run(first())
    rig.db.close()

    again = start(path, now=T0 + 5)

    async def second() -> None:
        await feed_book(again, T0 + 6, [("90", "5")], [("91", "5")])
        await feed_trade(again, T0 + 7, "89", "1", "t9")

    asyncio.run(second())
    account = again.futures.account(OWNER)
    assert account.positions(SYMBOL) == []
    assert account.wallet.balance("USDT").total == D("9989.81")
    again.db.close()
