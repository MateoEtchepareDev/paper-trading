"""F26 A tester, spot money on the live book matcher: OTO and OTOCO. Every number is worked by hand.

Fees are 0.1% (FeeSchedule default). A BUY pays its fee in the base asset (0.1% of the BTC it
gets); a SELL pays in quote. Start: 1000 USDT. The working BUY 1 BTC @100 locks 100 USDT, and the
book has ask 101 and bid 99, so the buy rests until a 99 trade sells into it.
"""

from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import BookMatcher, BookSettings
from papertrading.domain.exchange.fees import BNB, FeeSchedule, commission
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import OrderRequest, OrderStatus, OrderType, Side, TimeInForce

from ..fixtures import BTCUSDT

D = Decimal
BUY = Side.BUY
SELL = Side.SELL


def make(
    balances: dict[str, str] | None = None, info: SymbolInfo = BTCUSDT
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
    qty: str,
    price: str | None = None,
    stop: str | None = None,
) -> OrderRequest:
    tif = TimeInForce.GTC if order_type in (OrderType.LIMIT, OrderType.STOP_LOSS_LIMIT) else None
    return OrderRequest(
        symbol="BTCUSDT",
        side=side,
        type=order_type,
        quantity=D(qty),
        price=None if price is None else D(price),
        stop_price=None if stop is None else D(stop),
        time_in_force=tif,
    )


def working_buy() -> OrderRequest:
    return req(BUY, OrderType.LIMIT, "1", "100")


def pending_sell(qty: str = "0.999") -> OrderRequest:
    return req(SELL, OrderType.LIMIT_MAKER, qty, "110")


def rest_on_book(matcher: BookMatcher) -> None:
    matcher.on_book(book(1000, [("101", "1")], [("99", "1")]))


def usdt(wallet: Wallet) -> tuple[Decimal, Decimal]:
    balance = wallet.balance("USDT")
    return balance.free, balance.locked


def btc(wallet: Wallet) -> tuple[Decimal, Decimal]:
    balance = wallet.balance("BTC")
    return balance.free, balance.locked


def test_oto_money_at_each_step_reconciles_and_the_sell_is_the_net_fill() -> None:
    # Partial 0.4 BTC at 100: 40 USDT spent, 60 still locked. Fee 0.1% of 0.4 BTC = 0.0004 BTC,
    # so 0.3996 BTC arrives. Nothing of the pending SELL is placed yet.
    _account, matcher, wallet = make()
    rest_on_book(matcher)
    working, sell = matcher.place_list(working_buy(), [pending_sell()], now=1000)
    matcher.on_trade(trade(1100, "99", "0.4", SELL, "t1"))
    assert usdt(wallet) == (D("900"), D("60"))
    assert btc(wallet) == (D("0.3996"), D("0"))
    assert sell.status is OrderStatus.PENDING_NEW
    # The remaining 0.6 fills: fee 0.0006, so 0.5994 more. In all 0.999 BTC is held, all of it
    # for the pending SELL, which is 0.999 and so fits the net fill exactly.
    matcher.on_trade(trade(1200, "99", "0.6", SELL, "t2"))
    assert working.status is OrderStatus.FILLED
    assert sell.orig_qty == D("0.999")
    assert usdt(wallet) == (D("900"), D("0"))
    assert btc(wallet) == (D("0"), D("0.999"))
    # USDT in total: 1000 - 100 (the buy) = 900 free, nothing else. BTC in total: 0.999.
    assert sum(usdt(wallet)) + D("100") == D("1000")
    assert sum(btc(wallet)) == D("0.999")


def test_pending_sell_larger_than_the_net_fill_is_refused_and_nothing_is_placed() -> None:
    # A 1 BTC working buy nets 0.999 BTC after its 0.1% fee. A pending SELL of 1 BTC can never be
    # funded, so the list is refused on pendingQuantity and the account is untouched.
    account, matcher, wallet = make()
    rest_on_book(matcher)
    with pytest.raises(DomainError) as exc:
        matcher.place_list(working_buy(), [pending_sell("1")], now=1000)
    assert "pendingQuantity" in exc.value.info.message or "0.999" in exc.value.info.message
    assert account.open_orders() == []
    assert usdt(wallet) == (D("1000"), D("0"))


def test_pending_sell_of_exactly_the_net_fill_is_accepted_at_placement() -> None:
    # The boundary: 0.999 is accepted, 0.9991 is refused.
    _account, matcher, _wallet = make()
    rest_on_book(matcher)
    _working, sell = matcher.place_list(working_buy(), [pending_sell("0.999")], now=1000)
    assert sell.status is OrderStatus.PENDING_NEW
    with pytest.raises(DomainError):
        matcher.place_list(working_buy(), [pending_sell("0.9991")], now=1001)


def test_otoco_working_cancel_after_partial_fill_keeps_the_filled_part_and_cancels_both_legs() -> (
    None
):
    # Working BUY 1 @100, partly filled 0.4: 0.3996 BTC is kept and 60 USDT locked is released.
    # The pending pair (SELL 0.999 @110 above, SELL 0.999 stop 90 below) was never placed, and
    # cancelling the working order cancels the whole list, so both legs end CANCELED.
    # USDT: 900 free + 60 released = 960. BTC: 0.3996 free, nothing locked.
    account, matcher, wallet = make()
    rest_on_book(matcher)
    below = req(SELL, OrderType.STOP_LOSS, "0.999", stop="90")
    working, upper, lower = matcher.place_list(working_buy(), [pending_sell(), below], now=1000)
    matcher.on_trade(trade(1100, "99", "0.4", SELL, "t1"))
    assert (upper.status, lower.status) == (OrderStatus.PENDING_NEW, OrderStatus.PENDING_NEW)
    matcher.cancel(working.order_id, now=1150)
    assert working.status is OrderStatus.CANCELED
    assert (upper.status, lower.status) == (OrderStatus.CANCELED, OrderStatus.CANCELED)
    assert account.open_orders() == []
    assert usdt(wallet) == (D("960"), D("0"))
    assert btc(wallet) == (D("0.3996"), D("0"))


def test_bnb_fee_when_paid_in_bnb_leaves_the_full_quantity_on_the_domain_commission() -> None:
    # The fee commission with BNB: 0.001 x 100 x (1 - 0.25) = 0.075 USDT, at BNB 600 USDT that is
    # 0.000125 BNB (rounded down to 8 places). The BTC received stays the full 1 BTC.
    # With no BNB in the wallet, the fee is 0.1% of the BTC bought: 0.001 BTC.
    fees = FeeSchedule(use_bnb=True)
    paid = commission(BUY, D("100"), D("1"), True, BTCUSDT, fees, D("1"), D("600"))
    assert paid == (D("0.000125"), BNB)
    unpaid = commission(BUY, D("100"), D("1"), True, BTCUSDT, fees, D("0"), D("600"))
    assert unpaid == (D("0.001"), "BTC")
