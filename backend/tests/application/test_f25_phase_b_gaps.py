"""F25 phase B gaps: a MARK trigger per symbol on live futures, and trailing peaks that survive a
restart. Hand numbers: the owner holds 10,000 USDT in the futures wallet. A market buy of 0.1 at
the ask 50,000 fills in full (the book's only ask). A SELL stop at 49,000 reduce-only protects the
long. The book's only bid is 49,990, so a stop that fires fills 0.1 at 49,990."""

from decimal import Decimal
from pathlib import Path

from application.f25_match_support import SYMBOL, T0, Rig, feed_book, feed_trade
from papertrading.application.futures_matching import key_of
from papertrading.application.ports import MarkUpdate
from papertrading.domain.exchange.futures import PositionSide
from papertrading.domain.exchange.wallet import WalletKind
from papertrading.domain.models import OrderRequest, OrderStatus, OrderType, Side

D = Decimal
OWNER = "bot1"


def _fund(rig: Rig) -> None:
    rig.service.attach(OWNER)  # the owner's matcher must see the book feed
    rig.wallets.spot.credit("USDT", D("10000"))
    rig.wallets.transfer("USDT", D("10000"), WalletKind.SPOT, WalletKind.FUTURES)
    rig.service.fund(OWNER, D("10000"))


async def _long_with_stop(rig: Rig, trigger: str) -> int:
    """A long 0.1 bought at 50,000, then a reduce-only SELL stop at 49,000 on `trigger`."""
    _fund(rig)
    await feed_book(rig, T0, [("49990", "1")], [("50000", "1")])
    await rig.service.place(
        OWNER, OrderRequest(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("0.1"))
    )
    rig.service.set_trigger_price_type(OWNER, SYMBOL, trigger)
    stop = await rig.service.place(
        OWNER,
        OrderRequest(
            SYMBOL,
            Side.SELL,
            OrderType.STOP_LOSS,
            quantity=D("0.1"),
            stop_price=D("49000"),
            reduce_only=True,
        ),
    )
    return stop.order_id


async def test_mark_trigger_is_set_per_symbol_and_fires_on_the_mark_only(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "mark.db")
    stop_id = await _long_with_stop(rig, "MARK")
    account = rig.service.account(OWNER)

    assert account.trigger_price_type(SYMBOL) == "MARK"
    assert account.order(stop_id).trigger_price_type == "MARK"
    # A trade print at 48,900 is below the stop, but the stop watches the mark (still 50,000 here).
    await feed_trade(rig, T0 + 1_000, "48900", "1", "t1")
    assert account.order(stop_id).status == OrderStatus.NEW

    # The mark at 48,900 reaches the stop: a market sell fills 0.1 at the bid 49,990.
    rig.service.on_mark(MarkUpdate(SYMBOL, D("48900"), D("0.0001"), T0 + 2_000))
    assert account.order(stop_id).status == OrderStatus.FILLED
    assert account.positions(SYMBOL) == []
    assert account.fills()[-1].price == D("49990")


async def test_last_trigger_ignores_the_mark_and_fires_on_a_trade(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "last.db")
    stop_id = await _long_with_stop(rig, "LAST")
    account = rig.service.account(OWNER)

    # The same mark move does nothing on a LAST stop: no trade printed yet.
    rig.service.on_mark(MarkUpdate(SYMBOL, D("48900"), D("0.0001"), T0 + 2_000))
    assert account.order(stop_id).status == OrderStatus.NEW
    # A trade at 48,900 fires it. The book is refreshed first: a stale book waits (F14).
    await feed_book(rig, T0 + 2_500, [("49990", "1")], [("50000", "1")])
    await feed_trade(rig, T0 + 3_000, "48900", "1", "t2")
    assert account.order(stop_id).status == OrderStatus.FILLED
    assert account.positions(SYMBOL) == []


async def test_a_mark_trigger_can_be_set_per_symbol_without_touching_others(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "per.db")
    _fund(rig)
    rig.service.set_trigger_price_type(OWNER, SYMBOL, "MARK")
    account = rig.service.account(OWNER)

    assert account.trigger_price_type(SYMBOL) == "MARK"
    assert account.trigger_price_type("ETHUSDT") == "LAST"


async def test_trailing_peak_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "trail.db"
    rig = Rig(path)
    _fund(rig)
    await feed_book(rig, T0, [("49990", "1")], [("50000", "1")])
    await rig.service.place(
        OWNER, OrderRequest(SYMBOL, Side.BUY, OrderType.MARKET, quantity=D("0.1"))
    )
    # A trailing sell 1% (100 bips) below the peak, reduce-only: the peak starts at 50,000.
    trail = await rig.service.place(
        OWNER,
        OrderRequest(
            SYMBOL,
            Side.SELL,
            OrderType.STOP_LOSS,
            quantity=D("0.1"),
            trailing_delta=100,
            reduce_only=True,
        ),
    )
    # The price climbs to 52,000: the peak moves, so the stop now sits at 51,480.
    await feed_trade(rig, T0 + 1_000, "52000", "0.1", "t3")
    before = rig.matching.snapshot_of(key_of(OWNER)).trails[trail.order_id]
    assert before.extreme == D("52000")

    # Restart: the same journal, a new matcher. The peak comes back from the journal.
    restarted = Rig(path, now=T0 + 2_000)
    restarted.service.attach(OWNER)
    after = restarted.matching.snapshot_of(key_of(OWNER)).trails[trail.order_id]
    assert after.extreme == D("52000")
    assert restarted.service.account(OWNER).positions(SYMBOL)[0].side == PositionSide.BOTH
