"""F26 A1 live: an OTO survives a restart while its working order is partly filled (F15 harness).

Fees 0.1%. The working BUY 1 @100 gets 0.4 BTC on the 99 trade: fee 0.0004, so 0.3996 BTC. The
rest (0.6) fills after the restart; then 0.999 BTC is in, and the pending SELL 0.999 @110 is placed.
Its fill: 0.999 at 110 gives 109.89 USDT, fee 0.10989, so 109.78011 USDT. Start: 10000 USDT.
"""

from decimal import Decimal
from pathlib import Path

from application.paper_support import Clock, book_event
from application.paper_support import trade as paper_trade
from application.test_f15_paper import assert_reconciled, closed, started
from papertrading.application.trading import LegArgs, ListArgs
from papertrading.domain.models import OrderStatus, OrderType, Side

D = Decimal


async def test_restart_mid_oto_keeps_the_pending_leg_and_places_it_on_the_fill(
    tmp_path: Path,
) -> None:
    path = tmp_path / "db.sqlite"
    clock = Clock(1000)
    book, _, _, trading, _ = await started(path, clock)
    await book.live.handle(book_event(1000, asks=[("101", "1")], bids=[("95", "1")]))
    working, sell = await trading.place_list(
        ListArgs(
            symbol="BTCUSDT",
            side=Side.BUY,
            list_type="OTO",
            working=LegArgs(OrderType.LIMIT, quantity=D("1"), price=D("100")),
            pending=(LegArgs(OrderType.LIMIT_MAKER, quantity=D("0.999"), price=D("110")),),
        )
    )
    clock.now = 1001
    await book.live.handle(paper_trade(1001, "99", "0.4", Side.SELL, tid="t1"))
    await closed(book)

    reopened, store2, _, _, _ = await started(path, Clock(5000))
    assert reopened.account.order(working.order_id).status is OrderStatus.PARTIALLY_FILLED
    assert reopened.account.order(sell.order_id).status is OrderStatus.PENDING_NEW
    assert reopened.wallets.spot.balance("BTC").free == D("0.3996")

    await reopened.live.handle(book_event(5001, asks=[("101", "1")], bids=[("95", "1")]))
    await reopened.live.handle(paper_trade(5002, "99", "0.6", Side.SELL, tid="t2"))
    assert reopened.account.order(working.order_id).status is OrderStatus.FILLED
    assert reopened.account.order(sell.order_id).status is OrderStatus.NEW
    assert reopened.wallets.spot.balance("BTC").locked == D("0.999")

    await reopened.live.handle(paper_trade(5003, "111", "0.999", Side.BUY, tid="t3"))
    assert reopened.account.order(sell.order_id).status is OrderStatus.FILLED
    assert reopened.wallets.spot.balance("USDT").free == D("10009.78011")
    assert reopened.wallets.spot.balance("BTC").locked == D("0")
    assert_reconciled(reopened, store2)
    await closed(reopened)
