"""F26 A tester, futures and the live/backtest pair. Every number is worked by hand.

Fees are 0.1% (maker and taker) on notional. The owner has 10,000 USDT at 10x isolated.
Live book: bid 99, ask 101 unless a test says otherwise. A buy limit 1 @100 rests; a 99 sell
trade fills it at 100 (fee 0.1), and it is then a long of 1 BTC.
"""

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest

from application.f25_match_support import OWNER, SYMBOL, T0, Rig, feed_book, feed_trade
from application.f25_support import at, build, market_order, request, series
from papertrading.application.futures_requests import build_request
from papertrading.application.runs import RunStatus
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.futures import PositionMode, PositionSide
from papertrading.domain.models import (
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

D = Decimal
SEC = 1000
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


def limit(side: Side, price: str, qty: str = "1", **extra: object) -> OrderRequest:
    fields: dict[str, object] = {"time_in_force": TimeInForce.GTC, **extra}
    return OrderRequest(
        symbol=SYMBOL,
        side=side,
        type=OrderType.LIMIT,
        quantity=D(qty),
        price=D(price),
        **fields,  # type: ignore[arg-type]
    )


def usdt_total(rig: Rig) -> Decimal:
    return rig.futures.account(OWNER).wallet.balance("USDT").total


async def open_long(rig: Rig, t: int = T0 + 1) -> None:
    """Bid 99, ask 101; a buy limit 1 @100 is filled by a 99 sell trade: long 1 at 100."""
    await feed_book(rig, t, [("99", "1")], [("101", "1")])
    await place(rig, limit(Side.BUY, "100"), t + 1)
    await feed_trade(rig, t + 2, "99", "1", f"open-{t}")


# ---------------------------------------------------------------------------------------------
# 2. set_position_stops keeps an unrelated reduce-only order.
# ---------------------------------------------------------------------------------------------


def test_position_stops_keep_an_unrelated_reduce_only_limit(tmp_path: Path) -> None:
    # Long 1 @100 (entry fee 0.1). A person's reduce-only SELL LIMIT 1 @110 is open. Setting the
    # position TP 120 / SL 90 replaces only the earlier closePosition pair (there is none here),
    # so the reduce-only limit must stay NEW and the two new closePosition orders join it: 3 open.
    rig = start(tmp_path / "stops.db")
    fund(rig)

    async def scenario() -> None:
        await open_long(rig)
        limit_order = await place(rig, limit(Side.SELL, "110", reduce_only=True), T0 + 10)
        assert limit_order.status is OrderStatus.NEW
        rig.service.set_position_stops(OWNER, SYMBOL, PositionSide.BOTH, D("120"), D("90"))
        assert limit_order.status is OrderStatus.NEW
        types = sorted(str(o.type) for o in rig.service.account(OWNER).open_orders(SYMBOL))
        assert len(types) == 3

    asyncio.run(scenario())
    rig.db.close()


def test_a_second_position_stop_replaces_the_first_pair_but_not_the_limit(tmp_path: Path) -> None:
    # The first pair (TP 120, SL 90) is replaced by a new pair (TP 130, SL 80). The reduce-only
    # limit at 110 is kept. Open orders after the second call: the limit and the new pair (3).
    rig = start(tmp_path / "replace.db")
    fund(rig)

    async def scenario() -> None:
        await open_long(rig)
        keep = await place(rig, limit(Side.SELL, "110", reduce_only=True), T0 + 10)
        first = rig.service.set_position_stops(OWNER, SYMBOL, PositionSide.BOTH, D("120"), D("90"))
        assert [o.status for o in first] == [OrderStatus.NEW, OrderStatus.NEW]
        second = rig.service.set_position_stops(OWNER, SYMBOL, PositionSide.BOTH, D("130"), D("80"))
        assert [o.status for o in first] == [OrderStatus.CANCELED, OrderStatus.CANCELED]
        assert keep.status is OrderStatus.NEW
        assert {o.stop_price for o in second} == {D("130"), D("80")}
        opened = rig.service.account(OWNER).open_orders(SYMBOL)
        assert len(opened) == 3

    asyncio.run(scenario())
    rig.db.close()


# ---------------------------------------------------------------------------------------------
# 3. Attached TP/SL: placed on the full fill, closePosition quantity.
# ---------------------------------------------------------------------------------------------


def test_hedge_mode_each_leg_keeps_its_own_stops(tmp_path: Path) -> None:
    # Hedge mode. LONG 1 @100 (buy limit filled by a 99 sell, fee 0.1) and SHORT 1 @100 (sell
    # limit filled by a 101 buy, fee 0.1). LONG stops: TP 120, SL 90. SHORT stops: TP 60, SL 130.
    # Then the bid 120 / ask 121 and a 121 buy trade: only the LONG take profit fires, at the
    # bid 120: P&L +20, exit fee 0.12. The LONG SL is cancelled; the SHORT pair is untouched.
    # Wallet: 10000 - 0.1 - 0.1 + 20 - 0.12 = 10019.68 USDT. The SHORT is still open at -1.
    rig = start(tmp_path / "hedge.db")
    fund(rig)
    rig.futures.set_position_mode(OWNER, PositionMode.HEDGE, T0)

    async def scenario() -> None:
        await open_long_hedge(rig)
        await feed_book(rig, T0 + 20, [("99", "1")], [("101", "1")])
        short = await place(rig, limit(Side.SELL, "100", position_side="SHORT"), T0 + 21)
        await feed_trade(rig, T0 + 22, "101", "1", "open-short", Side.BUY)
        assert short.status is OrderStatus.FILLED
        rig.service.set_position_stops(OWNER, SYMBOL, PositionSide.LONG, D("120"), D("90"))
        rig.service.set_position_stops(OWNER, SYMBOL, PositionSide.SHORT, D("60"), D("130"))
        await feed_book(rig, T0 + 30, [("120", "1")], [("121", "1")])
        await feed_trade(rig, T0 + 31, "121", "1", "tp-long", Side.BUY)
        account = rig.futures.account(OWNER)
        sizes = {p.side: p.size for p in account.positions(SYMBOL)}
        assert sizes == {PositionSide.SHORT: D("-1")}
        open_now = rig.service.account(OWNER).open_orders(SYMBOL)
        assert sorted(o.stop_price for o in open_now if o.stop_price) == [D("60"), D("130")]

    asyncio.run(scenario())
    assert usdt_total(rig) == D("10019.68")
    rig.db.close()


async def open_long_hedge(rig: Rig) -> None:
    await feed_book(rig, T0 + 1, [("99", "1")], [("101", "1")])
    await place(rig, limit(Side.BUY, "100", position_side="LONG"), T0 + 2)
    await feed_trade(rig, T0 + 3, "99", "1", "open-long")


def test_attached_stops_wait_for_the_full_fill_then_close_the_whole_leg(tmp_path: Path) -> None:
    # Buy limit 1 @100 with TP 120 and SL 90. A 0.4 partial fill (fee 0.04) places nothing: only
    # the entry is open. The rest (0.6, fee 0.06) completes it; now the TP and SL are placed as
    # closePosition orders for the whole leg: quantity 1, not reduce-only.
    rig = start(tmp_path / "attach.db")
    fund(rig)

    async def scenario() -> None:
        await feed_book(rig, T0 + 1, [("99", "1")], [("101", "1")])
        entry = await place(
            rig,
            limit(Side.BUY, "100", attached_take_profit=D("120"), attached_stop_loss=D("90")),
            T0 + 2,
        )
        await feed_trade(rig, T0 + 3, "99", "0.4", "p1")
        assert entry.status is OrderStatus.PARTIALLY_FILLED
        assert [o.order_id for o in rig.service.account(OWNER).open_orders(SYMBOL)] == [
            entry.order_id
        ]
        await feed_trade(rig, T0 + 4, "99", "0.6", "p2")
        assert entry.status is OrderStatus.FILLED
        tp, sl = rig.service.account(OWNER).open_orders(SYMBOL)
        assert (tp.type, sl.type) == (TP_CLOSE, SL_CLOSE)
        assert tp.close_position and sl.close_position
        assert tp.orig_qty == D("1") and sl.orig_qty == D("1")
        assert not tp.reduce_only and not sl.reduce_only

    asyncio.run(scenario())
    rig.db.close()


# ---------------------------------------------------------------------------------------------
# 4. closePosition when the position is closed by hand or flips before the trigger.
# ---------------------------------------------------------------------------------------------


def test_position_stops_do_not_open_a_position_after_a_manual_close(tmp_path: Path) -> None:
    # Long 1 @100, position TP 120 / SL 90. A manual reduce-only SELL 1 closes it at the bid 99:
    # loss 1, fee 0.099. Then a trade at 121 would fire the TP; it must not open anything.
    # Wallet: 10000 - 0.1 (entry fee) - 1 (loss) - 0.099 (exit fee) = 9998.801 USDT.
    rig = start(tmp_path / "manual.db")
    fund(rig)

    async def scenario() -> None:
        await open_long(rig)
        pair = rig.service.set_position_stops(OWNER, SYMBOL, PositionSide.BOTH, D("120"), D("90"))
        await place(rig, limit(Side.SELL, "99", reduce_only=True), T0 + 10)
        await feed_trade(rig, T0 + 11, "99", "1", "manual-sell", Side.SELL)
        assert rig.futures.account(OWNER).positions(SYMBOL) == []
        await feed_book(rig, T0 + 12, [("120", "1")], [("121", "1")])
        await feed_trade(rig, T0 + 13, "121", "1", "t-up", Side.BUY)
        assert rig.futures.account(OWNER).positions(SYMBOL) == []
        assert all(o.status is not OrderStatus.FILLED for o in pair)

    asyncio.run(scenario())
    assert usdt_total(rig) == D("9998.801")
    rig.db.close()


def test_position_stops_do_not_add_to_a_position_that_flipped(tmp_path: Path) -> None:
    # Long 1 @100 with a position TP (SELL closePosition 120) and SL (SELL closePosition 90).
    # A SELL market of 2 at the bid 99 flips the leg to short 1 @99. The old closePosition TP is
    # a SELL: if it fires at 121 it would add to the short (to -2). It must not.
    rig = start(tmp_path / "flip.db")
    fund(rig)

    async def scenario() -> None:
        await open_long(rig)
        rig.service.set_position_stops(OWNER, SYMBOL, PositionSide.BOTH, D("120"), D("90"))
        await place(
            rig,
            OrderRequest(
                symbol=SYMBOL,
                side=Side.SELL,
                type=OrderType.MARKET,
                quantity=D("2"),
            ),
            T0 + 10,
        )
        sizes = [p.size for p in rig.futures.account(OWNER).positions(SYMBOL)]
        assert sizes == [D("-1")]
        await feed_book(rig, T0 + 12, [("120", "1")], [("121", "1")])
        await feed_trade(rig, T0 + 13, "121", "1", "t-up", Side.BUY)
        sizes_after = [p.size for p in rig.futures.account(OWNER).positions(SYMBOL)]
        assert sizes_after in ([D("-1")], [])

    asyncio.run(scenario())
    rig.db.close()


# ---------------------------------------------------------------------------------------------
# 5. GTD: the 600 s rule, the milliseconds, and expiry across a restart.
# ---------------------------------------------------------------------------------------------


def gtd(good_till: int) -> OrderRequest:
    return limit(
        Side.BUY,
        "90",
        time_in_force=TimeInForce.GTD,
        good_till_date=good_till,
    )


def test_gtd_inside_or_exactly_at_600_seconds_is_refused(tmp_path: Path) -> None:
    # The spec: more than 600 s ahead. T0 + 600000 is exactly 600 s: refused. T0 + 600999 drops to
    # T0 + 600000 (the ms are dropped), so it is refused too.
    rig = start(tmp_path / "gtd.db")
    fund(rig)

    async def scenario() -> None:
        await feed_book(rig, T0 + 1, [("99", "1")], [("101", "1")])
        for raw in (T0 + 600_000, T0 + 600_999):
            with pytest.raises(DomainError):
                await place(rig, gtd(raw), T0 + 2)

    asyncio.run(scenario())
    rig.db.close()


def test_gtd_just_past_600_seconds_is_accepted_and_keeps_whole_seconds(tmp_path: Path) -> None:
    # T0 + 601999 drops its 999 ms to T0 + 601000 (601 s ahead): accepted, expiry stored as
    # T0 + 601000.
    rig = start(tmp_path / "gtd_ok.db")
    fund(rig)

    async def scenario() -> None:
        await feed_book(rig, T0 + 1, [("99", "1")], [("101", "1")])
        placed = await place(rig, gtd(T0 + 601_999), T0 + 2)
        assert placed.status is OrderStatus.NEW
        assert placed.good_till_date == T0 + 601_000

    asyncio.run(scenario())
    rig.db.close()


def test_gtd_order_expires_on_the_first_event_after_its_time_before_it_can_fill(
    tmp_path: Path,
) -> None:
    # A GTD buy 1 @90 expires at T0 + 700000. It rests at T0 + 2 (bid 99, ask 101, so no fill).
    # At T0 + 700002 a sell trade at 89 would fill it, but the expiry (700000 <= 700002) is applied
    # first: the order is EXPIRED, nothing fills, and no position opens.
    rig = start(tmp_path / "gtd_live.db")
    fund(rig)

    async def scenario() -> None:
        await feed_book(rig, T0 + 1, [("99", "1")], [("101", "1")])
        placed = await place(rig, gtd(T0 + 700_000), T0 + 2)
        assert placed.status is OrderStatus.NEW
        await feed_trade(rig, T0 + 700_002, "89", "1", "after-expiry", Side.SELL)
        assert placed.status is OrderStatus.EXPIRED
        assert rig.futures.account(OWNER).positions(SYMBOL) == []
        assert usdt_total(rig) == D("10000")

    asyncio.run(scenario())
    rig.db.close()


def test_gtd_order_expires_across_a_restart_and_is_not_filled_later(tmp_path: Path) -> None:
    # A GTD buy 1 @90 expires at T0 + 700000. The owner restarts at T0 + 800000, after the expiry.
    # A trade at 89 that would fill it must not fill it: the order is EXPIRED.
    path = tmp_path / "gtd_restart.db"
    rig = start(path)
    fund(rig)

    async def first() -> None:
        await feed_book(rig, T0 + 1, [("99", "1")], [("101", "1")])
        placed = await place(rig, gtd(T0 + 700_000), T0 + 2)
        assert placed.status is OrderStatus.NEW

    asyncio.run(first())
    rig.db.close()

    again = start(path, now=T0 + 800_000)

    async def second() -> None:
        await feed_book(again, T0 + 800_001, [("88", "1")], [("101", "1")])
        await feed_trade(again, T0 + 800_002, "89", "1", "late", Side.SELL)
        (order,) = again.service.account(OWNER).history()
        assert order.status is OrderStatus.EXPIRED
        assert again.futures.account(OWNER).positions(SYMBOL) == []

    asyncio.run(second())
    again.db.close()


# ---------------------------------------------------------------------------------------------
# 6. Trailing -2021 and callbackRate bounds.
# ---------------------------------------------------------------------------------------------


def trailing(side: Side, activation: str, rate: str) -> None:
    build_request(
        SYMBOL,
        side.value,
        "TRAILING_STOP_MARKET",
        D("1"),
        None,
        D(activation),
        None,
        True,
        "BOTH",
        callback_rate=D(rate),
    )


def test_trailing_activation_equal_to_the_latest_price_is_refused_for_buy_and_sell(
    tmp_path: Path,
) -> None:
    # The latest trade is 100. A SELL trailing needs its activation above 100; a BUY one below.
    # Equal is already crossed, so both are refused with -2021.
    rig = start(tmp_path / "trail.db")
    fund(rig)

    async def scenario() -> None:
        await feed_book(rig, T0 + 1, [("99", "5")], [("101", "5")])
        await feed_trade(rig, T0 + 2, "100", "0.1", "t1", Side.BUY)
        for side in (Side.SELL, Side.BUY):
            req = OrderRequest(
                symbol=SYMBOL,
                side=side,
                type=OrderType.STOP_MARKET,
                quantity=D("1"),
                stop_price=D("100"),
                trailing_delta=10,
            )
            with pytest.raises(DomainError) as exc:
                await place(rig, req, T0 + 3)
            assert exc.value.info.binance_code == -2021

    asyncio.run(scenario())
    rig.db.close()


def test_callback_rate_bounds_are_0_1_to_20_inclusive() -> None:
    # 0.1 and 20 are accepted (10 and 2000 basis points); 0.09 and 20.01 are refused.
    assert (
        build_request(
            SYMBOL,
            "SELL",
            "TRAILING_STOP_MARKET",
            D("1"),
            None,
            None,
            None,
            True,
            "BOTH",
            callback_rate=D("0.1"),
        ).trailing_delta
        == 10
    )
    assert (
        build_request(
            SYMBOL,
            "SELL",
            "TRAILING_STOP_MARKET",
            D("1"),
            None,
            None,
            None,
            True,
            "BOTH",
            callback_rate=D("20"),
        ).trailing_delta
        == 2000
    )
    for rate in ("0.09", "20.01"):
        with pytest.raises(DomainError):
            trailing(Side.SELL, "100", rate)


# ---------------------------------------------------------------------------------------------
# 7. Backtest and live on the same prices.
# ---------------------------------------------------------------------------------------------


def test_attached_tp_and_sl_in_one_candle_the_stop_wins_as_on_spot_without_the_magnifier() -> None:
    # Buy 0.1 at market fills at 50,000 (fee 5). The attached TP SELL 52,000 and SL SELL 48,000
    # are placed. Offset 3's candle spans 47,900 to 52,100: both trigger in the same candle and
    # there is no finer data. The spot OCO rule without the magnifier keeps the stop (the worse
    # outcome). The stop fills at 48,000: P&L -200, exit fee 4.80. Balance 10,000 - 5 - 200 - 4.80
    # = 9,790.20.
    plan = {
        0: [
            market_order(
                "BUY",
                "0.1",
                attached_take_profit="52000",
                attached_stop_loss="48000",
            )
        ]
    }
    candle = {3: (50000.0, 52100.0, 47900.0, 50000.0)}
    record = asyncio.run(
        build(at(plan), trades=series(changes=candle), marks=series()).execute(
            request(leverage=20, margin_mode="ISOLATED")
        )
    )
    assert record.status is RunStatus.DONE
    assert abs(float(record.equity_curve[-1].equity) - 9790.20) < 0.01


def test_attached_tp_and_sl_live_matches_the_backtest_on_the_same_prices(tmp_path: Path) -> None:
    # The backtest test above on live prices: buy 0.1 @50,000 with TP 52,000 and SL 48,000. The
    # entry fills at 50,000 (maker fee 5). The book is bid 52,000 / ask 52,100 when the take
    # profit fires, so it fills at the bid 52,000: P&L 0.1 x 2,000 = 200, exit fee 5.20, and the
    # stop is cancelled. Balance 10,000 - 5 + 200 - 5.20 = 10,189.80, as in the backtest.
    rig = start(tmp_path / "pair.db")
    fund(rig)

    async def scenario() -> None:
        await feed_book(rig, T0 + 1, [("49900", "1")], [("50100", "1")])
        entry = await place(
            rig,
            limit(
                Side.BUY,
                "50000",
                qty="0.1",
                attached_take_profit=D("52000"),
                attached_stop_loss=D("48000"),
            ),
            T0 + 2,
        )
        await feed_trade(rig, T0 + 3, "49900", "0.1", "e1")
        assert entry.status is OrderStatus.FILLED
        await feed_book(rig, T0 + 4, [("52000", "1")], [("52100", "1")])
        await feed_trade(rig, T0 + 5, "52100", "0.1", "x1", Side.BUY)
        exits = [o for o in rig.service.account(OWNER).history() if o.order_id != entry.order_id]
        tp = next(o for o in exits if o.type is TP_CLOSE)
        sl = next(o for o in exits if o.type is SL_CLOSE)
        assert tp.status is OrderStatus.FILLED
        assert sl.status is OrderStatus.CANCELED
        exit_fill = rig.service.account(OWNER).fills()[-1]
        assert exit_fill.price == D("52000")

    asyncio.run(scenario())
    assert usdt_total(rig) == D("10189.80")
    rig.db.close()


def test_attached_tp_and_sl_backtest_matches_live_on_the_same_prices() -> None:
    # The live test above on candles: the entry is at 50,000 (flat), and offset 3 spans 50,000 to
    # 52,100 with a close of 52,000, so only the take profit (52,000) fires, not the stop (48,000).
    # Balance 10,000 - 5 + 200 - 5.20 = 10,189.80, the same as the live run.
    plan = {
        0: [
            market_order(
                "BUY",
                "0.1",
                attached_take_profit="52000",
                attached_stop_loss="48000",
            )
        ]
    }
    candle = {3: (50000.0, 52100.0, 50000.0, 52000.0)}
    record = asyncio.run(
        build(at(plan), trades=series(changes=candle), marks=series()).execute(
            request(leverage=20, margin_mode="ISOLATED")
        )
    )
    assert record.status is RunStatus.DONE
    assert abs(float(record.equity_curve[-1].equity) - 10189.80) < 0.01
