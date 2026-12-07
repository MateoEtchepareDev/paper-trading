from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import BookMatcher, BookSettings
from papertrading.domain.exchange.events import Event, EventType
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    Fill,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

from ..fixtures import BTCUSDT

D = Decimal
SYMBOLS: dict[str, SymbolInfo] = {"BTCUSDT": BTCUSDT}
GTC = TimeInForce.GTC
IOC = TimeInForce.IOC
FOK = TimeInForce.FOK
Levels = list[tuple[str, str]]


def make(
    balances: dict[str, str] | None = None,
    settings: BookSettings | None = None,
) -> tuple[Account, BookMatcher, Wallet]:
    wallet = Wallet({k: D(v) for k, v in (balances or {"USDT": "100000", "BTC": "10"}).items()})
    account = Account(wallet, SYMBOLS, FeeSchedule(), owner_id="test")
    return account, BookMatcher(account, settings or BookSettings(), SYMBOLS), wallet


def book(t: int, asks: Levels, bids: Levels | None = None) -> OrderBook:
    return OrderBook(
        "BTCUSDT",
        t,
        tuple((D(p), D(q)) for p, q in (bids or [])),
        tuple((D(p), D(q)) for p, q in asks),
    )


def trade(
    t: int, price: str, qty: str, side: Side = Side.BUY, trade_id: str | None = None
) -> PublicTrade:
    return PublicTrade("BTCUSDT", t, D(price), D(qty), side, trade_id)


def market(side: Side, qty: str | None = None, quote: str | None = None) -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=side,
        type=OrderType.MARKET,
        quantity=D(qty) if qty is not None else None,
        quote_order_qty=D(quote) if quote is not None else None,
    )


def limit(side: Side, price: str, qty: str, tif: TimeInForce = GTC) -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=side,
        type=OrderType.LIMIT,
        quantity=D(qty),
        price=D(price),
        time_in_force=tif,
    )


def maker(side: Side, price: str, qty: str) -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=side,
        type=OrderType.LIMIT_MAKER,
        quantity=D(qty),
        price=D(price),
    )


def stop(
    side: Side,
    order_type: OrderType,
    qty: str,
    stop_price: str | None = None,
    price: str | None = None,
    trailing: int | None = None,
    tif: TimeInForce | None = None,
) -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=side,
        type=order_type,
        quantity=D(qty),
        stop_price=D(stop_price) if stop_price is not None else None,
        price=D(price) if price is not None else None,
        trailing_delta=trailing,
        time_in_force=tif,
    )


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def pairs(fills: list[Fill]) -> list[tuple[str, str]]:
    return [(_plain(f.price), _plain(f.qty)) for f in fills]


def trades_of(account: Account) -> list[Event]:
    return [e for e in account.drain_events() if e.type is EventType.TRADE]


# AC1: market orders walk the book.


def test_market_buy_walks_levels_with_one_fill_per_level() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "0.5"), ("101", "0.3"), ("102", "1")]))
    order = matcher.place(market(Side.BUY, qty="1"), now=1000)
    fills = account.fills()
    assert pairs(fills) == [("100", "0.5"), ("101", "0.3"), ("102", "0.2")]
    assert [f.is_maker for f in fills] == [False, False, False]
    assert [f.commission for f in fills] == [D("0.0005"), D("0.0003"), D("0.0002")]
    assert {f.commission_asset for f in fills} == {"BTC"}
    assert sum(f.quote_qty for f in fills) / D("1") == D("100.7")
    assert order.status is OrderStatus.FILLED
    assert wallet.balance("USDT").free == D("99899.3")
    assert wallet.balance("USDT").locked == D("0")
    assert wallet.balance("BTC").free == D("10.999")


def test_market_sell_walks_bids_and_pays_quote_fee() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("99", "0.1"), ("98", "1")]))
    order = matcher.place(market(Side.SELL, qty="0.4"), now=1000)
    fills = account.fills()
    assert pairs(fills) == [("99", "0.1"), ("98", "0.3")]
    assert [f.commission_asset for f in fills] == ["USDT", "USDT"]
    assert order.status is OrderStatus.FILLED
    assert wallet.balance("BTC").free == D("9.6")
    assert wallet.balance("USDT").free == D("100039.2607")


def test_quote_order_qty_spends_quote_level_by_level() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "0.5"), ("101", "0.3"), ("102", "1")]))
    order = matcher.place(market(Side.BUY, quote="150"), now=1000)
    fills = account.fills()
    assert pairs(fills) == [("100", "0.5"), ("101", "0.3"), ("102", "0.68333")]
    assert order.status is OrderStatus.FILLED
    assert order.executed_qty == D("1.48333")
    assert sum(f.quote_qty for f in fills) == D("149.99966")
    assert wallet.balance("USDT").locked == D("0")


def test_depth_exceeded_fills_remainder_at_last_level_plus_slippage() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "0.5"), ("101", "0.2")]))
    order = matcher.place(market(Side.BUY, qty="1"), now=1000)
    # 101 * 1.0002 = 101.0202, rounded up to the 0.01 tick against the buyer.
    assert pairs(account.fills()) == [("100", "0.5"), ("101", "0.2"), ("101.03", "0.3")]
    assert order.status is OrderStatus.FILLED
    notes = [e for e in matcher.drain_events() if e.type is EventType.BOOK_DEPTH_EXCEEDED]
    assert len(notes) == 1
    assert notes[0].data["qty"] == "0.3"


def test_market_order_without_any_price_raises_no_market_data() -> None:
    _, matcher, _ = make()
    with pytest.raises(DomainError) as caught:
        matcher.place(market(Side.BUY, qty="1"), now=1000)
    assert caught.value.info.code == ErrorCode.NO_MARKET_DATA


def test_book_with_more_than_twenty_levels_is_rejected() -> None:
    levels = [(str(100 + i), "1") for i in range(21)]
    with pytest.raises(ValueError):
        book(1000, asks=levels)


def test_market_order_fills_when_book_is_exactly_two_seconds_old() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")]))
    order = matcher.place(market(Side.BUY, qty="1"), now=3000)
    assert order.status is OrderStatus.FILLED


def test_stale_book_does_not_fill_market_order_until_next_update() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")]))
    order = matcher.place(market(Side.BUY, qty="1"), now=5000)
    assert order.status is OrderStatus.NEW
    assert account.fills() == []
    matcher.on_book(book(5100, asks=[("105", "1")]))
    assert order.status is OrderStatus.FILLED
    assert [(f.price, f.time) for f in account.fills()] == [(D("105"), 5100)]


def test_pending_market_order_expires_after_ten_seconds_with_hint() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")]))
    order = matcher.place(market(Side.BUY, qty="1"), now=5000)
    assert matcher.on_tick(14_999) == []
    expired = matcher.on_tick(15_000)
    assert expired == [order]
    assert order.status is OrderStatus.EXPIRED
    notes = [e for e in matcher.drain_events() if e.type is EventType.NO_MARKET_DATA]
    assert len(notes) == 1
    assert notes[0].data["code"] == "no_market_data"
    assert "10000 ms" in notes[0].data["hint"]
    assert account.fills() == []


def test_stale_book_is_not_used_by_marketable_limit() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")]))
    order = matcher.place(limit(Side.BUY, "101", "1", IOC), now=11_001)
    assert order.status is OrderStatus.EXPIRED
    assert account.fills() == []


# AC2: marketable limits, time in force and LIMIT_MAKER.


def _ladder() -> Levels:
    return [("100", "0.5"), ("101", "0.3"), ("102", "1")]


def test_gtc_marketable_limit_takes_then_rests_the_rest() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=_ladder()))
    order = matcher.place(limit(Side.BUY, "101", "1"), now=1000)
    assert pairs(account.fills()) == [("100", "0.5"), ("101", "0.3")]
    assert all(not f.is_maker for f in account.fills())
    assert order.status is OrderStatus.PARTIALLY_FILLED
    assert order.executed_qty == D("0.8")
    assert order in account.open_orders()


def test_ioc_takes_what_it_can_and_expires_the_rest() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=_ladder()))
    order = matcher.place(limit(Side.BUY, "101", "1", IOC), now=1000)
    assert len(account.fills()) == 2
    assert order.status is OrderStatus.EXPIRED
    assert order.executed_qty == D("0.8")


def test_ioc_below_the_touch_expires_without_fill() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=_ladder()))
    order = matcher.place(limit(Side.BUY, "99", "1", IOC), now=1000)
    assert order.status is OrderStatus.EXPIRED
    assert account.fills() == []


def test_fok_is_all_or_nothing() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=_ladder()))
    order = matcher.place(limit(Side.BUY, "101", "1", FOK), now=1000)
    assert order.status is OrderStatus.EXPIRED
    assert account.fills() == []
    assert wallet.balance("USDT").free == D("100000")
    filled = matcher.place(limit(Side.BUY, "101", "0.8", FOK), now=1000)
    assert filled.status is OrderStatus.FILLED
    assert len(account.fills()) == 2


def test_limit_maker_that_would_take_is_rejected_with_binance_2010() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("99", "1")]))
    with pytest.raises(DomainError) as caught:
        matcher.place(maker(Side.BUY, "100.5", "1"), now=1000)
    assert caught.value.info.code == ErrorCode.WOULD_TAKE
    assert caught.value.info.binance_code == -2010
    assert account.open_orders() == []
    assert wallet.balance("USDT").free == D("100000")


def test_limit_maker_sell_at_the_best_bid_is_rejected() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("99", "1")]))
    with pytest.raises(DomainError) as caught:
        matcher.place(maker(Side.SELL, "99", "1"), now=1000)
    assert caught.value.info.code == ErrorCode.WOULD_TAKE


def test_passive_limit_maker_rests() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("99", "1")]))
    order = matcher.place(maker(Side.BUY, "99.5", "1"), now=1000)
    assert order.status is OrderStatus.NEW
    assert account.fills() == []


# AC3: resting limits.


def test_trade_strictly_through_a_resting_buy_gives_partial_maker_fill() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    fills = matcher.on_trade(trade(1100, "98.5", "0.4", Side.SELL))
    assert pairs(fills) == [("99", "0.4")]
    assert fills[0].is_maker
    assert fills[0].commission == D("0.0004")
    assert order.status is OrderStatus.PARTIALLY_FILLED
    assert account.fills() == fills


def test_trade_touching_the_limit_does_not_fill() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    assert matcher.on_trade(trade(1100, "99", "5")) == []


def test_each_trade_is_used_once_and_completes_the_order() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    first = matcher.on_trade(trade(1100, "98.5", "0.4"))
    second = matcher.on_trade(trade(1200, "98", "5"))
    assert pairs(first) == [("99", "0.4")]
    assert pairs(second) == [("99", "0.6")]
    assert order.status is OrderStatus.FILLED


def test_trade_before_or_at_the_order_time_is_ignored() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(800, asks=[("100", "1")], bids=[("98", "1")]))
    matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    assert matcher.on_trade(trade(900, "98", "1")) == []
    assert matcher.on_trade(trade(1000, "98", "1")) == []


def test_trade_through_a_resting_sell_fills_above_the_limit() -> None:
    _account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("102", "1")], bids=[("100", "1")]))
    order = matcher.place(limit(Side.SELL, "101", "1"), now=1000)
    assert matcher.on_trade(trade(1100, "101", "1", Side.BUY)) == []
    fills = matcher.on_trade(trade(1200, "101.5", "0.2", Side.BUY))
    assert pairs(fills) == [("101", "0.2")]
    assert order.status is OrderStatus.PARTIALLY_FILLED
    assert wallet.balance("BTC").locked == D("0.8")


def test_crossed_book_fills_from_levels_strictly_better_than_limit() -> None:
    _account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    fills = matcher.on_book(book(1100, asks=[("98.5", "0.3"), ("99.5", "1")]))
    assert pairs(fills) == [("99", "0.3")]
    assert fills[0].is_maker
    assert fills[0].time == 1100
    assert order.status is OrderStatus.PARTIALLY_FILLED


def test_book_touching_the_limit_does_not_fill() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    assert matcher.on_book(book(1100, asks=[("99", "1")])) == []


# AC4: stops, trailing stops and OCO.


def test_stop_loss_market_sell_triggers_on_trade_at_or_below_stop() -> None:
    _account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("94", "0.6"), ("93", "1")]))
    order = matcher.place(stop(Side.SELL, OrderType.STOP_LOSS, "1", stop_price="95"), now=1000)
    assert matcher.on_trade(trade(1100, "96", "1")) == []
    fills = matcher.on_trade(trade(1200, "95", "1", Side.SELL))
    assert pairs(fills) == [("94", "0.6"), ("93", "0.4")]
    assert order.status is OrderStatus.FILLED


def test_stop_loss_limit_places_limit_at_trigger_then_rests() -> None:
    _account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("94.2", "0.5"), ("93", "1")]))
    order = matcher.place(
        stop(Side.SELL, OrderType.STOP_LOSS_LIMIT, "1", stop_price="95", price="94", tif=GTC),
        now=1000,
    )
    triggered = matcher.on_trade(trade(1100, "94.5", "1", Side.SELL))
    assert pairs(triggered) == [("94.2", "0.5")]
    assert not triggered[0].is_maker
    assert order.status is OrderStatus.PARTIALLY_FILLED
    rested = matcher.on_trade(trade(1200, "94.5", "1", Side.BUY))
    assert pairs(rested) == [("94", "0.5")]
    assert rested[0].is_maker
    assert order.status is OrderStatus.FILLED


@pytest.mark.parametrize(
    ("side", "order_type", "stop_price", "fires", "holds"),
    [
        (Side.BUY, OrderType.TAKE_PROFIT, "110", "109", "111"),
        (Side.BUY, OrderType.STOP_LOSS, "110", "111", "109"),
        (Side.SELL, OrderType.TAKE_PROFIT, "110", "111", "109"),
        (Side.SELL, OrderType.STOP_LOSS, "110", "109", "111"),
    ],
)
def test_stop_direction_follows_last_trade_price(
    side: Side, order_type: OrderType, stop_price: str, fires: str, holds: str
) -> None:
    _, matcher, _ = make()
    matcher.on_book(
        book(1000, asks=[("108", "1"), ("112", "1")], bids=[("108", "1"), ("106", "1")])
    )
    order = matcher.place(stop(side, order_type, "1", stop_price=stop_price), now=1000)
    assert matcher.on_trade(trade(1100, holds, "1")) == []
    assert order.status is OrderStatus.NEW
    matcher.on_book(
        book(1150, asks=[("108", "1"), ("112", "1")], bids=[("108", "1"), ("106", "1")])
    )
    matcher.on_trade(trade(1200, fires, "1"))
    assert order.status is OrderStatus.FILLED


def test_trailing_sell_triggers_after_one_percent_retrace_from_best_trade() -> None:
    _account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("103", "1")]))
    matcher.on_trade(trade(500, "100", "0.1"))
    order = matcher.place(stop(Side.SELL, OrderType.STOP_LOSS, "1", trailing=100), now=1000)
    matcher.on_trade(trade(1100, "105", "0.1"))
    matcher.on_book(book(1150, asks=[("100", "1")], bids=[("103.5", "1")]))
    matcher.on_trade(trade(1200, "104", "0.1"))
    assert order.status is OrderStatus.NEW
    fills = matcher.on_trade(trade(1300, "103.9", "0.1", Side.SELL))
    assert pairs(fills) == [("103.5", "1")]
    assert order.status is OrderStatus.FILLED


def test_trailing_stop_waits_for_its_activation_price() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("103", "1")]))
    matcher.on_trade(trade(500, "100", "0.1"))
    order = matcher.place(
        stop(Side.SELL, OrderType.STOP_LOSS, "1", stop_price="105", trailing=100), now=1000
    )
    matcher.on_trade(trade(1100, "104", "0.1"))
    matcher.on_trade(trade(1200, "106", "0.1"))
    matcher.on_trade(trade(1300, "105", "0.1"))
    assert order.status is OrderStatus.NEW
    matcher.on_book(book(1350, asks=[("100", "1")], bids=[("104.5", "1")]))
    matcher.on_trade(trade(1400, "104.9", "0.1"))
    assert order.status is OrderStatus.FILLED


def test_oco_stop_leg_expires_the_limit_leg() -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("88", "1")]))
    above = maker(Side.SELL, "110", "1")
    below = stop(Side.SELL, OrderType.STOP_LOSS, "1", stop_price="90")
    upper, lower = account.place_oco(above, below, D("100"), 1000)
    matcher.on_trade(trade(1100, "89", "0.1", Side.SELL))
    assert lower.status is OrderStatus.FILLED
    assert upper.status is OrderStatus.EXPIRED
    assert pairs(account.fills()) == [("88", "1")]
    assert wallet.balance("BTC").locked == D("0")


def test_oco_limit_leg_fill_expires_the_stop_leg() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("88", "1")]))
    upper, lower = account.place_oco(
        maker(Side.SELL, "110", "1"),
        stop(Side.SELL, OrderType.STOP_LOSS, "1", stop_price="90"),
        D("100"),
        1000,
    )
    fills = matcher.on_trade(trade(1100, "111", "0.5", Side.BUY))
    assert pairs(fills) == [("110", "0.5")]
    assert upper.status is OrderStatus.PARTIALLY_FILLED
    assert lower.status is OrderStatus.EXPIRED


def test_stop_triggered_on_stale_book_waits_for_next_book() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("94", "1")]))
    order = matcher.place(stop(Side.SELL, OrderType.STOP_LOSS, "1", stop_price="95"), now=1500)
    fills = matcher.on_trade(trade(5000, "94", "1", Side.SELL))
    assert fills == []
    assert order.status is OrderStatus.NEW
    matcher.on_book(book(5100, asks=[("100", "1")], bids=[("93", "1")]))
    assert pairs(account.fills()) == [("93", "1")]
    assert order.status is OrderStatus.FILLED


def test_cancel_removes_a_pending_market_order() -> None:
    _, matcher, wallet = make()
    matcher.on_book(book(1000, asks=[("100", "1")]))
    order = matcher.place(market(Side.BUY, qty="1"), now=5000)
    canceled = matcher.cancel(order.order_id, 5001)
    assert canceled.status is OrderStatus.CANCELED
    assert matcher.on_tick(20_000) == []
    assert wallet.balance("USDT").locked == D("0")


def test_events_carry_account_events_in_one_drain() -> None:
    account, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")]))
    matcher.place(market(Side.BUY, qty="1"), now=1000)
    types = [e.type for e in matcher.drain_events()]
    assert EventType.ORDER_NEW in types
    assert EventType.TRADE in types
    assert EventType.ORDER_FILLED in types
    assert matcher.drain_events() == []
    assert account.drain_events() == []


def test_same_crossed_snapshot_repeated_fills_once() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    snapshot = [("98.5", "0.3"), ("99.5", "1")]
    filled: list[Fill] = []
    for t in range(1100, 1600, 100):
        filled += matcher.on_book(book(t, asks=snapshot))
    assert pairs(filled) == [("99", "0.3")]
    assert order.executed_qty == D("0.3")


def test_more_quantity_at_a_crossed_level_fills_only_the_increment() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    matcher.on_book(book(1100, asks=[("98.5", "0.3"), ("99.5", "1")]))
    grown = matcher.on_book(book(1200, asks=[("98.5", "0.5"), ("99.5", "1")]))
    assert pairs(grown) == [("99", "0.2")]
    assert order.executed_qty == D("0.5")


def test_uncross_then_cross_again_fills_again() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(1000, asks=[("100", "1")], bids=[("98", "1")]))
    order = matcher.place(limit(Side.BUY, "99", "1"), now=1000)
    first = matcher.on_book(book(1100, asks=[("98.5", "0.3")]))
    assert pairs(first) == [("99", "0.3")]
    assert matcher.on_book(book(1200, asks=[("100", "1")])) == []
    again = matcher.on_book(book(1300, asks=[("98.5", "0.3")]))
    assert pairs(again) == [("99", "0.3")]
    assert order.executed_qty == D("0.6")


def test_trade_without_id_is_not_deduplicated() -> None:
    _, matcher, _ = make()
    matcher.on_book(book(800, asks=[("101", "1")], bids=[("98", "1")]))
    matcher.place(limit(Side.BUY, "100", "1"), now=1000)
    assert pairs(matcher.on_trade(trade(1200, "99.99", "0.4"))) == [("100", "0.4")]
    assert pairs(matcher.on_trade(trade(1200, "99.99", "0.4"))) == [("100", "0.4")]


def test_trade_id_memory_forgets_only_after_ten_thousand_newer_ids() -> None:
    from papertrading.domain.exchange.book_matcher import TRADE_ID_MEMORY

    _, matcher, _ = make()
    matcher.on_book(book(800, asks=[("101", "1")], bids=[("98", "1")]))
    matcher.place(limit(Side.BUY, "100", "1"), now=1000)
    matcher.on_trade(trade(1100, "99.99", "0.1", trade_id="first"))
    for i in range(TRADE_ID_MEMORY):
        matcher.on_trade(trade(1200, "101.5", "0.1", Side.BUY, trade_id=f"x{i}"))
    assert matcher.on_trade(trade(1300, "99.99", "0.1", trade_id="first")) != []
    assert matcher.on_trade(trade(1400, "99.99", "0.1", trade_id="first")) == []
