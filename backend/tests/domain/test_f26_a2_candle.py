"""F26 A2 in a backtest (candle matcher, USDⓈ-M account). All numbers by hand.

Fees are zero and slippage is 0, so a fill is at its price. The account starts with 10,000 USDT at
10x isolated; 1 BTC at 100 locks 10 of margin. A market order fills at the open of the next candle,
and a stop placed after a fill is first checked on the candle after its own.

Trigger table (LAST): a SELL take profit fires when the high reaches its stop, a SELL stop when the
low falls to it; a BUY take profit fires when the low falls to its stop, a BUY stop when the high
reaches it. A gapping open fills at the stop, as the candle matcher does.
"""

from decimal import Decimal
from typing import Any

import pytest

from papertrading.domain.engine.magnifier import resolve_pair
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.brackets import load_bracket_book
from papertrading.domain.exchange.candle_matcher import CandleMatcher
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import MarginMode, PositionMode, PositionSide
from papertrading.domain.exchange.futures_account import FuturesAccount
from papertrading.domain.models import (
    Candle,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

from .fixtures import BTCUSDT

D = Decimal
SYMBOL = "BTCUSDT"
SYMBOLS = {SYMBOL: BTCUSDT}
MIN = 60_000
T1 = MIN  # the first candle; orders are placed at the open time of the candle before
TABLE = {
    "version": "a2",
    "generic": {
        "approximate": True,
        "brackets": [
            {"floor": "0", "cap": None, "max_leverage": 125, "mmr": "0.004", "cum": "0"},
        ],
    },
    "symbols": {},
}


def make(
    trigger: str = "LAST",
    mode: PositionMode = PositionMode.ONE_WAY,
    small: dict[int, tuple[Candle, ...]] | None = None,
) -> tuple[FuturesAccount, CandleMatcher]:
    account = FuturesAccount(
        SYMBOLS,
        load_bracket_book(dict(TABLE)),
        FeeSchedule(maker=D("0"), taker=D("0")),
        "USDT",
        D("10000"),
        leverage=10,
        margin_mode=MarginMode.ISOLATED,
        position_mode=mode,
        trigger_price_type=trigger,
    )
    settings = BacktestSettings(symbol=SYMBOL, initial_balances={}, slippage_bps=D("0"))
    if small is None:
        return account, CandleMatcher(account, settings, SYMBOLS)
    return account, CandleMatcher(account, settings, SYMBOLS, small, resolve_pair)


def bar(t: int, o: float, h: float, low: float, c: float) -> Candle:
    return Candle(t=t, o=o, h=h, l=low, c=c, v=1000.0)


def req(
    side: Side,
    order_type: OrderType,
    *,
    qty: str | None = None,
    stop: str | None = None,
    price: str | None = None,
    **extra: object,
) -> OrderRequest:
    return OrderRequest(
        symbol=SYMBOL,
        side=side,
        type=order_type,
        quantity=None if qty is None else D(qty),
        stop_price=None if stop is None else D(stop),
        price=None if price is None else D(price),
        **extra,  # type: ignore[arg-type]
    )


def close(side: Side, order_type: OrderType, stop: str, **extra: Any) -> OrderRequest:
    return req(side, order_type, stop=stop, close_position=True, **extra)


def open_long(account: FuturesAccount, matcher: CandleMatcher, qty: str = "1") -> None:
    """A BUY market placed at T1 - MIN, filled at the open of T1 (100)."""
    account.place(req(Side.BUY, OrderType.MARKET, qty=qty), D("100"), T1 - MIN)
    matcher.on_candle(bar(T1, 100, 100, 100, 100))


def open_short(account: FuturesAccount, matcher: CandleMatcher) -> None:
    account.place(req(Side.SELL, OrderType.MARKET, qty="1"), D("100"), T1 - MIN)
    matcher.on_candle(bar(T1, 100, 100, 100, 100))


def balance(account: FuturesAccount) -> Decimal:
    return account.wallet.balance("USDT").total


def test_take_profit_market_fires_at_120_and_cancels_the_stop_market() -> None:
    account, matcher = make()
    open_long(account, matcher)
    tp = account.place(close(Side.SELL, OrderType.TAKE_PROFIT_MARKET, "120"), D("100"), T1)
    sl = account.place(close(Side.SELL, OrderType.STOP_MARKET, "90"), D("100"), T1)
    assert matcher.on_candle(bar(T1 + MIN, 104, 105, 103, 104)) == []
    fills = matcher.on_candle(bar(T1 + 2 * MIN, 104, 121, 103, 115))

    # Long 1 from 100, closed at 120: +20 on 10,000 USDT.
    [fill] = fills
    assert fill.price == D("120") and fill.qty == D("1")
    assert tp.status is OrderStatus.FILLED
    assert sl.status is OrderStatus.CANCELED
    assert account.positions(SYMBOL) == []
    assert balance(account) == D("10020")


@pytest.mark.parametrize(
    ("entry", "order_type", "side", "stop", "candle", "expected_price"),
    [
        # Long 1: take profit SELL fires at high >= 110, stop SELL at low <= 95.
        ("long", OrderType.TAKE_PROFIT_MARKET, Side.SELL, "110", (100, 109, 99, 100), None),
        ("long", OrderType.TAKE_PROFIT_MARKET, Side.SELL, "110", (100, 111, 99, 100), "110"),
        ("long", OrderType.STOP_MARKET, Side.SELL, "95", (100, 101, 96, 100), None),
        ("long", OrderType.STOP_MARKET, Side.SELL, "95", (100, 101, 94, 100), "95"),
        # Short 1: take profit BUY fires at low <= 90, stop BUY at high >= 105.
        ("short", OrderType.TAKE_PROFIT_MARKET, Side.BUY, "90", (100, 101, 91, 100), None),
        ("short", OrderType.TAKE_PROFIT_MARKET, Side.BUY, "90", (100, 101, 89, 100), "90"),
        ("short", OrderType.STOP_MARKET, Side.BUY, "105", (100, 104, 99, 100), None),
        ("short", OrderType.STOP_MARKET, Side.BUY, "105", (100, 106, 99, 100), "105"),
    ],
)
def test_trigger_directions_for_long_and_short(
    entry: str,
    order_type: OrderType,
    side: Side,
    stop: str,
    candle: tuple[float, float, float, float],
    expected_price: str | None,
) -> None:
    account, matcher = make()
    if entry == "long":
        open_long(account, matcher)
    else:
        open_short(account, matcher)
    order = account.place(close(side, order_type, stop), D("100"), T1)
    o, h, low, c = candle
    matcher.on_candle(bar(T1 + MIN, o, h, low, c))

    if expected_price is None:
        assert order.status is OrderStatus.NEW
        assert account.positions(SYMBOL) != []
    else:
        assert order.status is OrderStatus.FILLED
        assert account.positions(SYMBOL) == []
        # The fill is at the stop; the P&L is 10 on a long 1 to 110, -5 on a long 1 to 95,
        # +10 on a short 1 to 90, -5 on a short 1 to 105.
        assert order.executed_qty == D("1")
        assert order.cummulative_quote_qty == D(expected_price)


def test_mark_trigger_fires_the_stop_on_the_mark_candle_only() -> None:
    account, matcher = make(trigger="MARK")
    open_long(account, matcher)
    order = account.place(close(Side.SELL, OrderType.STOP_MARKET, "95"), D("100"), T1)
    # The trade candle's low (96) does not reach 95; the mark candle's low (94) does.
    matcher.on_candle(bar(T1 + MIN, 100, 101, 96, 100), bar(T1 + MIN, 100, 101, 94, 100))

    # Filled at the stop, 95: long 1 from 100 loses 5 on 10,000 USDT.
    assert order.status is OrderStatus.FILLED
    assert order.cummulative_quote_qty == D("95")
    assert balance(account) == D("9995")


def test_close_position_closes_the_whole_leg_at_trigger() -> None:
    account, matcher = make()
    # Long 0.5 and 0.3 both fill at the open of T1, so the leg is 0.8 at 100.
    account.place(req(Side.BUY, OrderType.MARKET, qty="0.5"), D("100"), T1 - MIN)
    account.place(req(Side.BUY, OrderType.MARKET, qty="0.3"), D("100"), T1 - MIN)
    matcher.on_candle(bar(T1, 100, 100, 100, 100))
    stop = account.place(close(Side.SELL, OrderType.STOP_MARKET, "95"), D("100"), T1)
    assert stop.orig_qty == D("0.8")

    matcher.on_candle(bar(T1 + MIN, 100, 100, 94, 94))

    # 0.8 closed at 95: -4 on 10,000 USDT.
    assert stop.status is OrderStatus.FILLED
    assert stop.executed_qty == D("0.8")
    assert account.positions(SYMBOL) == []
    assert balance(account) == D("9996")


def test_close_position_is_cancelled_when_the_leg_is_closed_by_hand() -> None:
    account, matcher = make()
    open_long(account, matcher)
    stop = account.place(close(Side.SELL, OrderType.STOP_MARKET, "95"), D("100"), T1)
    account.place(req(Side.SELL, OrderType.MARKET, qty="1"), D("100"), T1)
    matcher.on_candle(bar(T1 + MIN, 100, 100, 100, 100))

    assert account.positions(SYMBOL) == []
    assert stop.status is OrderStatus.CANCELED
    # The stop's low (94) would have fired it; it does not, and nothing is sold twice.
    matcher.on_candle(bar(T1 + 2 * MIN, 100, 100, 94, 94))
    assert stop.executed_qty == D("0")
    assert balance(account) == D("10000")


def test_hedge_close_position_needs_the_closing_side() -> None:
    account, matcher = make(mode=PositionMode.HEDGE)
    account.place(
        req(Side.BUY, OrderType.MARKET, qty="1", position_side="LONG"), D("100"), T1 - MIN
    )
    matcher.on_candle(bar(T1, 100, 100, 100, 100))

    # Hedge LONG leg: SELL closes it, BUY LONG is refused (BUY+LONG).
    with pytest.raises(DomainError) as refused:
        account.place(
            close(Side.BUY, OrderType.STOP_MARKET, "110", position_side="LONG"), D("100"), T1
        )
    assert refused.value.info.code == "close_position_invalid"
    assert refused.value.info.location == "positionSide"
    ok = account.place(
        close(Side.SELL, OrderType.STOP_MARKET, "95", position_side="LONG"), D("100"), T1
    )
    assert ok.orig_qty == D("1")
    # No SHORT leg: a BUY+SHORT closePosition has nothing to close.
    with pytest.raises(DomainError) as flat:
        account.place(
            close(Side.BUY, OrderType.TAKE_PROFIT_MARKET, "90", position_side="SHORT"), D("100"), T1
        )
    assert flat.value.info.location == "closePosition"


def test_close_position_refusals_are_binance_shaped() -> None:
    with pytest.raises(DomainError) as quantity:
        req(Side.SELL, OrderType.STOP_MARKET, qty="1", stop="95", close_position=True)
    assert quantity.value.info.binance_code == -1106
    assert quantity.value.info.location == "quantity"

    with pytest.raises(DomainError) as reduce_only:
        close(Side.SELL, OrderType.STOP_MARKET, "95", reduce_only=True)
    assert reduce_only.value.info.binance_code == -1106
    assert reduce_only.value.info.location == "reduceOnly"

    with pytest.raises(DomainError) as on_limit:
        req(
            Side.SELL,
            OrderType.LIMIT,
            qty="1",
            price="95",
            time_in_force=TimeInForce.GTC,
            close_position=True,
        )
    assert on_limit.value.info.binance_code == -1106
    assert on_limit.value.info.location == "closePosition"

    with pytest.raises(DomainError) as no_quantity:
        req(Side.SELL, OrderType.STOP_MARKET, stop="95")
    assert no_quantity.value.info.code == ErrorCode.ORDER_SHAPE
    assert no_quantity.value.info.location == "quantity"


def test_close_position_on_a_flat_or_growing_leg_is_refused() -> None:
    account, matcher = make()
    with pytest.raises(DomainError) as flat:
        account.place(close(Side.SELL, OrderType.STOP_MARKET, "95"), D("100"), T1)
    assert flat.value.info.code == "close_position_invalid"

    open_long(account, matcher)
    with pytest.raises(DomainError) as growing:
        account.place(close(Side.BUY, OrderType.STOP_MARKET, "110"), D("100"), T1)
    assert growing.value.info.location == "closePosition"


def test_attached_take_profit_and_stop_are_placed_on_fill_and_one_cancels_the_other() -> None:
    account, matcher = make()
    entry = account.place(
        req(
            Side.BUY,
            OrderType.LIMIT,
            qty="1",
            price="100",
            time_in_force=TimeInForce.GTC,
            attached_take_profit=D("120"),
            attached_stop_loss=D("90"),
        ),
        D("100"),
        T1 - MIN,
    )
    matcher.on_candle(bar(T1, 101, 101, 99, 100))  # the limit buy fills at 100
    assert entry.status is OrderStatus.FILLED
    # Placed on fill, so they are open now and first checked on the next candle.
    tp, sl = account.open_orders(SYMBOL)
    assert (tp.type, sl.type) == (OrderType.TAKE_PROFIT_MARKET, OrderType.STOP_MARKET)
    assert (tp.position_side, sl.close_position, tp.link_id) == ("BOTH", True, sl.order_id)

    matcher.on_candle(bar(T1 + MIN, 100, 121, 100, 118))  # the take profit fires at 120
    assert tp.status is OrderStatus.FILLED
    assert sl.status is OrderStatus.CANCELED
    assert balance(account) == D("10020")


def test_attached_stop_firing_cancels_the_take_profit() -> None:
    account, matcher = make()
    account.place(
        req(
            Side.BUY,
            OrderType.LIMIT,
            qty="1",
            price="100",
            time_in_force=TimeInForce.GTC,
            attached_take_profit=D("120"),
            attached_stop_loss=D("90"),
        ),
        D("100"),
        T1 - MIN,
    )
    matcher.on_candle(bar(T1, 101, 101, 99, 100))
    matcher.on_candle(bar(T1 + MIN, 100, 101, 89, 95))  # the stop fires at 90

    # Long 1 from 100 stopped at 90: -10 on 10,000 USDT. The take profit is cancelled.
    assert account.open_orders(SYMBOL) == []
    assert balance(account) == D("9990")


def test_position_take_profit_and_stop_are_replaced_by_a_new_pair() -> None:
    account, matcher = make()
    open_long(account, matcher)
    first = account.set_position_stops(SYMBOL, PositionSide.BOTH, D("120"), D("90"), T1)
    second = account.set_position_stops(SYMBOL, PositionSide.BOTH, D("115"), None, T1 + MIN)

    assert [o.status for o in first] == [OrderStatus.CANCELED, OrderStatus.CANCELED]
    assert [o.stop_price for o in second] == [D("115")]
    matcher.on_candle(bar(T1 + 2 * MIN, 100, 116, 100, 110))  # TP at 115: +15 on 10,000
    assert second[0].status is OrderStatus.FILLED
    assert balance(account) == D("10015")


def test_good_till_date_expires_the_order_at_its_time_and_never_fills_it_after() -> None:
    account, matcher = make()
    # Placed at 60,000 ms; expiry 3,660,999 ms keeps its milliseconds only to the second:
    # 3,660,000 ms. More than 600 s after 60,000 (660,000) and before 253,402,300,799,000.
    order = account.place(
        req(
            Side.BUY,
            OrderType.LIMIT,
            qty="1",
            price="90",
            time_in_force=TimeInForce.GTD,
            good_till_date=3_660_999,
        ),
        D("100"),
        MIN,
    )
    assert order.good_till_date == 3_660_000
    for t in (2 * MIN, 3_540_000, 3_600_000):
        matcher.on_candle(bar(t, 95, 95, 95, 95))
        assert order.status is OrderStatus.NEW
    # The candle at 3,660,000 opens at the expiry and dips to 85; it is expired before it trades.
    matcher.on_candle(bar(3_660_000, 95, 95, 85, 90))
    assert order.status is OrderStatus.EXPIRED
    assert order.executed_qty == D("0")
    assert balance(account) == D("10000")


@pytest.mark.parametrize(
    ("raw", "stored"),
    [(661_000, 661_000), (661_999, 661_000), (253_402_300_798_999, 253_402_300_798_000)],
)
def test_good_till_date_drops_milliseconds_and_accepts_the_range(raw: int, stored: int) -> None:
    account, _ = make()
    order = account.place(
        req(
            Side.BUY,
            OrderType.LIMIT,
            qty="1",
            price="90",
            time_in_force=TimeInForce.GTD,
            good_till_date=raw,
        ),
        D("100"),
        60_000,
    )
    assert order.good_till_date == stored


@pytest.mark.parametrize("raw", [660_000, 660_999, 253_402_300_799_000])
def test_good_till_date_inside_600_seconds_or_past_the_limit_is_refused(raw: int) -> None:
    account, _ = make()
    with pytest.raises(DomainError) as exc:
        account.place(
            req(
                Side.BUY,
                OrderType.LIMIT,
                qty="1",
                price="90",
                time_in_force=TimeInForce.GTD,
                good_till_date=raw,
            ),
            D("100"),
            60_000,
        )
    assert exc.value.info.binance_code == -1102
    assert exc.value.info.location == "goodTillDate"


def test_mark_take_profit_for_a_short_fires_on_the_mark_low_only() -> None:
    account, matcher = make(trigger="MARK")
    open_short(account, matcher)
    order = account.place(close(Side.BUY, OrderType.TAKE_PROFIT_MARKET, "90"), D("100"), T1)
    # The trade low (91) does not reach 90; the mark low (89) does: the buy closes the short at 90.
    matcher.on_candle(bar(T1 + MIN, 100, 101, 91, 100), bar(T1 + MIN, 100, 101, 89, 100))

    # Short 1 from 100, bought back at 90: +10 on 10,000 USDT.
    assert order.status is OrderStatus.FILLED
    assert order.cummulative_quote_qty == D("90")
    assert balance(account) == D("10010")


def test_hedge_close_position_fires_on_the_leg_it_closes() -> None:
    account, matcher = make(mode=PositionMode.HEDGE)
    account.place(
        req(Side.BUY, OrderType.MARKET, qty="1", position_side="LONG"), D("100"), T1 - MIN
    )
    matcher.on_candle(bar(T1, 100, 100, 100, 100))
    stop = account.place(
        close(Side.SELL, OrderType.STOP_MARKET, "95", position_side="LONG"), D("100"), T1
    )
    matcher.on_candle(bar(T1 + MIN, 100, 100, 94, 94))

    # The LONG leg of 1 closes at 95: -5 on 10,000 USDT. No other leg was touched.
    assert stop.status is OrderStatus.FILLED
    assert account.positions(SYMBOL) == []
    assert balance(account) == D("9995")


# A take profit 120 and a stop loss 90 attached to the long 1 @100 of open_long (the pair is
# linked, as an attached pair is). The candle of T1 + MIN spans 89 to 121, so both trigger in it.
# Fees are 0, so balance = 10,000 + the realised P&L of the closed unit.
BOTH_TRIGGER = bar(T1 + MIN, 100, 121, 89, 100)


def attached_pair(account: FuturesAccount) -> None:
    account.set_position_stops("BTCUSDT", PositionSide.BOTH, D("120"), D("90"), T1)


def test_both_stops_in_one_candle_without_the_magnifier_keep_the_stop() -> None:
    # No small candles: the stop (the worse outcome) wins. SL fills at its stop 90 (the open
    # 100 is above it, so no gap): P&L 1 x (90 - 100) = -10, balance 9,990. The take profit is
    # cancelled.
    account, matcher = make()
    open_long(account, matcher)
    attached_pair(account)
    fills = matcher.on_candle(BOTH_TRIGGER)
    assert [f.price for f in fills] == [D("90")]
    assert balance(account) == D("9990")
    assert account.positions("BTCUSDT") == []


def test_magnifier_first_small_candle_takes_profit_first_and_the_stop_is_cancelled() -> None:
    # The 1 m candle at T1 + MIN: open 100, high 121, low 100, close 110. Its high reaches 120, its
    # low stays above 90, so the take profit leads. TP fills at 120: P&L 1 x (120 - 100) = +20,
    # balance 10,020. The stop loss is cancelled.
    small = {T1 + MIN: (bar(T1 + MIN, 100, 121, 100, 110),)}
    account, matcher = make(small=small)
    open_long(account, matcher)
    attached_pair(account)
    fills = matcher.on_candle(BOTH_TRIGGER)
    assert [f.price for f in fills] == [D("120")]
    assert balance(account) == D("10020")
    assert account.positions("BTCUSDT") == []


def test_magnifier_first_small_candle_hits_the_stop_first_and_the_stop_fills() -> None:
    # The 1 m candle: open 100, high 100, low 89, close 95. Only the stop (low 89 at or under 90)
    # triggers, so it leads and fills at 90: P&L -10, balance 9,990. The take profit is cancelled.
    small = {T1 + MIN: (bar(T1 + MIN, 100, 100, 89, 95),)}
    account, matcher = make(small=small)
    open_long(account, matcher)
    attached_pair(account)
    fills = matcher.on_candle(BOTH_TRIGGER)
    assert [f.price for f in fills] == [D("90")]
    assert balance(account) == D("9990")


def test_magnifier_both_legs_in_one_small_candle_stay_ambiguous_and_the_stop_fills() -> None:
    # One 1 m candle spanning 89 to 121 holds both triggers, so the magnifier cannot tell which
    # came first. The worse outcome is kept: the stop fills at 90, balance 9,990.
    small = {T1 + MIN: (bar(T1 + MIN, 100, 121, 89, 100),)}
    account, matcher = make(small=small)
    open_long(account, matcher)
    attached_pair(account)
    fills = matcher.on_candle(BOTH_TRIGGER)
    assert [f.price for f in fills] == [D("90")]
    assert balance(account) == D("9990")
