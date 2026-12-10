"""F26 A1 on the live book matcher: OTO and OTOCO (spot). All numbers by hand.

Fees are 0.1% (FeeSchedule default). A BUY pays its fee in the base asset (0.1% of the BTC it
gets); a SELL pays in quote (0.1% of the USDT it gets). The working BUY 1 BTC @100 locks 100 USDT.
The pending SELL is 0.999 BTC, the amount a 1 BTC buy leaves after its fee.
"""

from dataclasses import replace
from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import BookMatcher, BookSettings
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    Order,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

from ..fixtures import BTCUSDT

D = Decimal
GTC = TimeInForce.GTC
BUY = Side.BUY
SELL = Side.SELL


def make(
    balances: dict[str, str] | None = None,
    info: SymbolInfo = BTCUSDT,
) -> tuple[Account, BookMatcher, Wallet]:
    symbols = {"BTCUSDT": info}
    wallet = Wallet({k: D(v) for k, v in (balances or {"USDT": "1000", "BTC": "0"}).items()})
    account = Account(wallet, symbols, FeeSchedule(), owner_id="test")
    return account, BookMatcher(account, BookSettings(), symbols), wallet


def book(t: int, asks: list[tuple[str, str]], bids: list[tuple[str, str]]) -> OrderBook:
    return OrderBook(
        "BTCUSDT",
        t,
        tuple((D(p), D(q)) for p, q in bids),
        tuple((D(p), D(q)) for p, q in asks),
    )


def trade(t: int, price: str, qty: str, taker: Side, tid: str) -> PublicTrade:
    return PublicTrade("BTCUSDT", t, D(price), D(qty), taker, tid)


def req(
    side: Side,
    order_type: OrderType,
    qty: str | None = None,
    price: str | None = None,
    stop: str | None = None,
    quote: str | None = None,
) -> OrderRequest:
    tif = GTC if order_type in (OrderType.LIMIT, OrderType.STOP_LOSS_LIMIT) else None
    return OrderRequest(
        symbol="BTCUSDT",
        side=side,
        type=order_type,
        quantity=None if qty is None else D(qty),
        quote_order_qty=None if quote is None else D(quote),
        price=None if price is None else D(price),
        stop_price=None if stop is None else D(stop),
        time_in_force=tif,
    )


def working_buy() -> OrderRequest:
    return req(BUY, OrderType.LIMIT, "1", "100")


def pending_sell() -> OrderRequest:
    return req(SELL, OrderType.LIMIT_MAKER, "0.999", "110")


def rest_on_book(matcher: BookMatcher) -> None:
    # The ask is above the working buy's 100, so the buy rests; the bid is 95.
    matcher.on_book(book(1000, [("101", "1")], [("95", "1")]))


def usdt(wallet: Wallet) -> tuple[Decimal, Decimal]:
    balance = wallet.balance("USDT")
    return balance.free, balance.locked


def btc(wallet: Wallet) -> tuple[Decimal, Decimal]:
    balance = wallet.balance("BTC")
    return balance.free, balance.locked


def test_oto_working_fill_places_the_pending_sell_and_its_fills_add_up() -> None:
    # Working BUY 1 @100: the 99 trade fills it as maker. It gets 1 BTC less the 0.001 fee, so
    # 0.999 BTC, and the pending SELL 0.999 @110 is placed and locks it.
    # 0.5 BTC sold at 110 gives 55 USDT, fee 0.055, so 54.945. The last 0.499 gives 54.89 USDT,
    # fee 0.05489, so 54.83511. Total: 1000 - 100 + 54.945 + 54.83511 = 1009.78011 USDT.
    account, matcher, wallet = make()
    rest_on_book(matcher)
    working, sell = matcher.place_list(working_buy(), [pending_sell()], now=1000)
    assert usdt(wallet) == (D("900"), D("100"))
    assert sell.status is OrderStatus.PENDING_NEW
    assert btc(wallet) == (D("0"), D("0"))

    matcher.on_trade(trade(1100, "99", "1", SELL, "t1"))
    assert working.status is OrderStatus.FILLED
    assert sell.status is OrderStatus.NEW
    assert btc(wallet) == (D("0"), D("0.999"))
    assert usdt(wallet) == (D("900"), D("0"))

    first = matcher.on_trade(trade(1200, "111", "0.5", BUY, "t2"))
    assert [(f.price, f.qty, f.commission) for f in first] == [(D("110"), D("0.5"), D("0.055"))]
    assert sell.status is OrderStatus.PARTIALLY_FILLED

    second = matcher.on_trade(trade(1300, "111", "1", BUY, "t3"))
    assert [(f.price, f.qty, f.commission) for f in second] == [
        (D("110"), D("0.499"), D("0.05489"))
    ]
    assert sell.status is OrderStatus.FILLED
    assert usdt(wallet) == (D("1009.78011"), D("0"))
    assert btc(wallet) == (D("0"), D("0"))
    assert account.open_orders() == []


def test_oto_partial_fill_places_nothing_until_the_working_order_is_full() -> None:
    # 0.4 BTC fills: fee 0.0004, so 0.3996 BTC arrives, and 40 USDT is spent (60 stay locked).
    # The pending SELL is not in the book and locks nothing.
    account, matcher, wallet = make()
    rest_on_book(matcher)
    working, sell = matcher.place_list(working_buy(), [pending_sell()], now=1000)
    matcher.on_trade(trade(1100, "99", "0.4", SELL, "t1"))
    assert working.status is OrderStatus.PARTIALLY_FILLED
    assert sell.status is OrderStatus.PENDING_NEW
    assert [o.order_id for o in account.open_orders()] == [working.order_id]
    assert usdt(wallet) == (D("900"), D("60"))
    assert btc(wallet) == (D("0.3996"), D("0"))

    # The last 0.6 BTC: fee 0.0006, so 0.5994 more, 0.999 in all. Now the SELL is placed.
    matcher.on_trade(trade(1200, "99", "0.6", SELL, "t2"))
    assert working.status is OrderStatus.FILLED
    assert sell.status is OrderStatus.NEW
    assert btc(wallet) == (D("0"), D("0.999"))
    assert usdt(wallet) == (D("900"), D("0"))


def test_cancel_of_the_working_order_cancels_the_list_and_releases_the_funds() -> None:
    # After a 0.4 partial fill, cancelling the working order releases its 60 USDT and keeps the
    # 0.3996 BTC that did arrive. Nothing of the pending SELL was ever placed.
    account, matcher, wallet = make()
    rest_on_book(matcher)
    working, sell = matcher.place_list(working_buy(), [pending_sell()], now=1000)
    matcher.on_trade(trade(1100, "99", "0.4", SELL, "t1"))
    matcher.cancel(working.order_id, now=1150)
    assert working.status is OrderStatus.CANCELED
    assert sell.status is OrderStatus.CANCELED
    assert account.open_orders() == []
    assert usdt(wallet) == (D("960"), D("0"))
    assert btc(wallet) == (D("0.3996"), D("0"))


def test_cancel_before_any_fill_cancels_the_pending_legs_too() -> None:
    account, matcher, wallet = make()
    rest_on_book(matcher)
    working, sell = matcher.place_list(working_buy(), [pending_sell()], now=1000)
    matcher.cancel(working.order_id, now=1050)
    assert (working.status, sell.status) == (OrderStatus.CANCELED, OrderStatus.CANCELED)
    assert usdt(wallet) == (D("1000"), D("0"))
    assert account.open_orders() == []


def test_oto_market_pending_fills_at_the_bid_as_soon_as_the_working_order_fills() -> None:
    # The pending MARKET SELL 0.999 starts at once against the bid 88 (qty 1): 87.912 USDT,
    # fee 0.087912, so 87.824088 USDT. Total USDT: 900 + 87.824088 = 987.824088.
    _, matcher, wallet = make()
    matcher.on_book(book(1000, [("101", "1")], [("88", "1")]))
    working, sell = matcher.place_list(
        working_buy(), [req(SELL, OrderType.MARKET, "0.999")], now=1000
    )
    fills = matcher.on_trade(trade(1100, "99", "1", SELL, "t1"))
    assert working.status is OrderStatus.FILLED
    assert sell.status is OrderStatus.FILLED
    assert [(f.price, f.qty) for f in fills] == [(D("100"), D("1")), (D("88"), D("0.999"))]
    assert usdt(wallet) == (D("987.824088"), D("0"))
    assert btc(wallet) == (D("0"), D("0"))


def test_oto_limit_working_that_fills_at_once_places_the_pending_leg_at_once() -> None:
    # The ask 100 is at the limit, so the working BUY takes it on placement: 0.999 BTC arrives and
    # the pending SELL is placed in the same call.
    _, matcher, wallet = make()
    matcher.on_book(book(1000, [("100", "1")], [("95", "1")]))
    working, sell = matcher.place_list(working_buy(), [pending_sell()], now=1000)
    assert working.status is OrderStatus.FILLED
    assert sell.status is OrderStatus.NEW
    assert btc(wallet) == (D("0"), D("0.999"))


def _otoco() -> tuple[OrderRequest, OrderRequest]:
    return (
        req(SELL, OrderType.LIMIT_MAKER, "0.999", "110"),
        req(SELL, OrderType.STOP_LOSS, "0.999", None, "90"),
    )


def place_otoco(matcher: BookMatcher) -> tuple[Order, Order, Order]:
    working, upper, lower = matcher.place_list(working_buy(), list(_otoco()), now=1000)
    return working, upper, lower


def test_otoco_pending_pair_fills_one_leg_and_the_other_expires_like_an_oco() -> None:
    # The working BUY fills on the 99 trade: 0.999 BTC arrives and the pair locks it. The 89 trade
    # triggers the stop at 90, which sells 0.999 at the 88 bid: 87.912 USDT, fee 0.087912, so
    # 87.824088. The limit leg at 110 expires. USDT: 900 + 87.824088 = 987.824088.
    _, matcher, wallet = make()
    matcher.on_book(book(1000, [("101", "1")], [("88", "1")]))
    working, upper, lower = place_otoco(matcher)
    assert usdt(wallet) == (D("900"), D("100"))
    matcher.on_trade(trade(1100, "99", "1", SELL, "t1"))
    assert working.status is OrderStatus.FILLED
    assert (upper.status, lower.status) == (OrderStatus.NEW, OrderStatus.NEW)
    assert btc(wallet) == (D("0"), D("0.999"))
    fills = matcher.on_trade(trade(1200, "89", "0.1", SELL, "t2"))
    assert lower.status is OrderStatus.FILLED
    assert upper.status is OrderStatus.EXPIRED
    assert [(f.price, f.qty, f.commission) for f in fills] == [(D("88"), D("0.999"), D("0.087912"))]
    assert usdt(wallet) == (D("987.824088"), D("0"))
    assert btc(wallet) == (D("0"), D("0"))


def test_otoco_limit_leg_partial_fill_expires_the_stop_leg() -> None:
    # 0.5 BTC sold at 110 gives 55 USDT, fee 0.055, so 54.945 USDT. 0.499 BTC stays locked.
    account, matcher, wallet = make()
    matcher.on_book(book(1000, [("101", "1")], [("88", "1")]))
    _, upper, lower = place_otoco(matcher)
    matcher.on_trade(trade(1100, "99", "1", SELL, "t1"))
    fills = matcher.on_trade(trade(1200, "111", "0.5", BUY, "t2"))
    assert [(f.price, f.qty) for f in fills] == [(D("110"), D("0.5"))]
    assert upper.status is OrderStatus.PARTIALLY_FILLED
    assert lower.status is OrderStatus.EXPIRED
    assert [o.order_id for o in account.open_orders()] == [upper.order_id]
    assert usdt(wallet) == (D("954.945"), D("0"))
    assert btc(wallet) == (D("0"), D("0.499"))


def test_a_sell_working_order_funds_a_pending_buy_from_its_quote_proceeds() -> None:
    # Working SELL 1 @100 fills on a 101 trade: 100 USDT less the 0.1 fee gives 99.9 USDT. The
    # pending BUY 0.999 @100 needs 99.9 USDT, so it is placed and locks exactly that.
    _, matcher, wallet = make({"USDT": "1000", "BTC": "10"})
    matcher.on_book(book(1000, [("101", "1")], [("95", "1")]))
    working, buy = matcher.place_list(
        req(SELL, OrderType.LIMIT, "1", "100"),
        [req(BUY, OrderType.LIMIT, "0.999", "100")],
        now=1000,
    )
    matcher.on_trade(trade(1100, "101", "1", BUY, "t1"))
    assert working.status is OrderStatus.FILLED
    assert buy.status is OrderStatus.NEW
    assert usdt(wallet) == (D("1000"), D("99.9"))
    assert btc(wallet) == (D("9"), D("0"))


def test_cancel_of_a_working_sell_before_fill_cancels_the_list() -> None:
    account, matcher, wallet = make({"USDT": "1000", "BTC": "10"})
    matcher.on_book(book(1000, [("101", "1")], [("95", "1")]))
    working, buy = matcher.place_list(
        req(SELL, OrderType.LIMIT, "1", "100"),
        [req(BUY, OrderType.LIMIT, "0.999", "100")],
        now=1000,
    )
    matcher.cancel(working.order_id, now=1100)
    assert buy.status is OrderStatus.CANCELED
    assert account.open_orders() == []
    assert btc(wallet) == (D("10"), D("0"))


def _resting(account: Account, count: int) -> None:
    for _ in range(count):
        account.place(req(BUY, OrderType.LIMIT, "1", "5"), D("5"), 0)


def test_an_otoco_counts_three_orders_and_an_oto_two_toward_the_limit() -> None:
    # 197 open orders + an OTOCO (3) = 200, the limit. A further OTO (2) is refused, and the refusal
    # locks nothing.
    account, matcher, wallet = make({"USDT": "100000", "BTC": "10"})
    matcher.on_book(book(1000, [("101", "1")], [("95", "1")]))
    _resting(account, 197)
    matcher.place_list(working_buy(), list(_otoco()), now=1000)
    assert len(account.open_orders()) == 198
    locked_before = wallet.balance("USDT").locked
    with pytest.raises(DomainError) as exc:
        matcher.place_list(working_buy(), [pending_sell()], now=1000)
    assert exc.value.info.code == ErrorCode.FILTER_MAX_NUM_ORDERS
    assert wallet.balance("USDT").locked == locked_before


def test_an_oto_counts_two_and_is_refused_past_the_limit() -> None:
    account, matcher, _ = make({"USDT": "100000", "BTC": "10"})
    matcher.on_book(book(1000, [("101", "1")], [("95", "1")]))
    _resting(account, 198)
    matcher.place_list(working_buy(), [pending_sell()], now=1000)  # 198 + 2 = 200 is allowed
    with pytest.raises(DomainError) as exc:
        matcher.place_list(working_buy(), [pending_sell()], now=1000)  # 202 is not
    assert exc.value.info.code == ErrorCode.FILTER_MAX_NUM_ORDERS


def _refusal_cases() -> list[tuple[str, OrderRequest, list[OrderRequest]]]:
    return [
        ("workingType", req(BUY, OrderType.MARKET, "1"), [pending_sell()]),
        ("workingType", req(BUY, OrderType.STOP_LOSS, "1", None, "102"), [pending_sell()]),
        ("pendingSide", working_buy(), [req(BUY, OrderType.LIMIT_MAKER, "0.999", "110")]),
        ("pendingQuoteOrderQty", working_buy(), [req(SELL, OrderType.MARKET, quote="50")]),
        ("pendingQuantity", working_buy(), [req(SELL, OrderType.LIMIT_MAKER, "1", "110")]),
        (
            "pendingAboveType",
            working_buy(),
            [
                req(SELL, OrderType.MARKET, "0.999"),
                req(SELL, OrderType.STOP_LOSS, "0.999", None, "90"),
            ],
        ),
        (
            "pendingBelowType",
            working_buy(),
            [
                req(SELL, OrderType.LIMIT_MAKER, "0.999", "110"),
                req(SELL, OrderType.LIMIT, "0.999", "95"),
            ],
        ),
    ]


@pytest.mark.parametrize(("field", "working", "pending"), _refusal_cases())
def test_each_refusal_names_its_field_and_places_nothing(
    field: str, working: OrderRequest, pending: list[OrderRequest]
) -> None:
    account, matcher, wallet = make()
    matcher.on_book(book(1000, [("101", "1")], [("95", "1")]))
    with pytest.raises(DomainError) as exc:
        matcher.place_list(working, pending, now=1000)
    info = exc.value.info
    assert info.code == ErrorCode.ORDER_SHAPE
    assert info.location == field
    assert info.hint
    assert account.open_orders() == []
    assert usdt(wallet) == (D("1000"), D("0"))


def test_an_oto_on_a_symbol_without_oto_is_refused() -> None:
    _, matcher, _ = make(info=replace(BTCUSDT, oto_allowed=False))
    matcher.on_book(book(1000, [("101", "1")], [("95", "1")]))
    with pytest.raises(DomainError) as exc:
        matcher.place_list(working_buy(), [pending_sell()], now=1000)
    assert exc.value.info.location == "type"


def test_an_otoco_on_a_symbol_without_oco_is_refused() -> None:
    _, matcher, _ = make(info=replace(BTCUSDT, oco_allowed=False))
    matcher.on_book(book(1000, [("101", "1")], [("95", "1")]))
    with pytest.raises(DomainError) as exc:
        matcher.place_list(working_buy(), list(_otoco()), now=1000)
    assert exc.value.info.location == "type"
