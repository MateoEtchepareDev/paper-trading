import random
from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.events import Event, EventType
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.rules import round_price, round_qty
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import (
    Balance,
    Order,
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

from .fixtures import BNBUSDT, BTCUSDT, ETHBTC

D = Decimal
ZERO = D("0")
SYMBOLS: dict[str, SymbolInfo] = {"BTCUSDT": BTCUSDT, "ETHBTC": ETHBTC, "BNBUSDT": BNBUSDT}
GTC = TimeInForce.GTC


def _account(balances: dict[str, str], fees: FeeSchedule | None = None) -> tuple[Account, Wallet]:
    wallet = Wallet({k: D(v) for k, v in balances.items()})
    acct = Account(wallet, SYMBOLS, fees or FeeSchedule(), owner_id="test")
    return acct, wallet


def _limit(
    side: Side, price: str, qty: str, symbol: str = "BTCUSDT", cid: str | None = None
) -> OrderRequest:
    return OrderRequest(
        symbol=symbol,
        side=side,
        type=OrderType.LIMIT,
        quantity=D(qty),
        price=D(price),
        time_in_force=GTC,
        client_order_id=cid,
    )


def _assert_locks_match(acct: Account, wallet: Wallet) -> None:
    locked = acct.locked_by_asset()
    for asset in ("BTC", "USDT", "ETH", "BNB"):
        balance = wallet.balance(asset)
        assert balance.free >= ZERO
        assert balance.locked == locked.get(asset, ZERO), asset


def _types(events: list[Event]) -> list[EventType]:
    return [e.type for e in events]


# AC3: place locks the amounts from the table in the spec.
@pytest.mark.parametrize(
    ("req", "asset", "amount"),
    [
        (_limit(Side.BUY, "100", "2"), "USDT", D("200")),
        (
            OrderRequest("BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, D("2"), price=D("100")),
            "USDT",
            D("200"),
        ),
        (
            OrderRequest(
                "BTCUSDT",
                Side.BUY,
                OrderType.STOP_LOSS_LIMIT,
                D("2"),
                price=D("100"),
                stop_price=D("110"),
                time_in_force=GTC,
            ),
            "USDT",
            D("200"),
        ),
        (
            OrderRequest(
                "BTCUSDT",
                Side.BUY,
                OrderType.TAKE_PROFIT_LIMIT,
                D("2"),
                price=D("100"),
                stop_price=D("90"),
                time_in_force=GTC,
            ),
            "USDT",
            D("200"),
        ),
        # 500 quote exactly
        (
            OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("500")),
            "USDT",
            D("500"),
        ),
        # BUY MARKET quantity 2 at ref 100: 100 * 2 * 1.05 = 210
        (OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quantity=D("2")), "USDT", D("210")),
        # BUY STOP_LOSS quantity 2 at ref 100: 100 * 2 * 1.05 = 210
        (
            OrderRequest("BTCUSDT", Side.BUY, OrderType.STOP_LOSS, D("2"), stop_price=D("110")),
            "USDT",
            D("210"),
        ),
        # BUY TAKE_PROFIT with trailing delta: 210 as well
        (
            OrderRequest("BTCUSDT", Side.BUY, OrderType.TAKE_PROFIT, D("2"), trailing_delta=100),
            "USDT",
            D("210"),
        ),
        (_limit(Side.SELL, "100", "2"), "BTC", D("2")),
        (OrderRequest("BTCUSDT", Side.SELL, OrderType.MARKET, quantity=D("2")), "BTC", D("2")),
        (
            OrderRequest("BTCUSDT", Side.SELL, OrderType.STOP_LOSS, D("2"), stop_price=D("90")),
            "BTC",
            D("2"),
        ),
    ],
)
def test_place_locks_the_table_amount(req: OrderRequest, asset: str, amount: Decimal) -> None:
    acct, wallet = _account({"USDT": "10000", "BTC": "10"})
    before = wallet.balance(asset).free
    order = acct.place(req, D("100"), now=1)
    assert order.status is OrderStatus.NEW
    assert wallet.balance(asset).locked == amount
    assert wallet.balance(asset).free == before - amount
    _assert_locks_match(acct, wallet)


def test_place_short_of_funds_raises_with_hint_and_stores_nothing() -> None:
    acct, wallet = _account({"USDT": "150"})
    with pytest.raises(DomainError) as exc:
        acct.place(_limit(Side.BUY, "100", "2"), D("100"), now=1)
    assert exc.value.info.code == ErrorCode.INSUFFICIENT_BALANCE
    assert exc.value.info.hint is not None
    assert "needs 200 USDT" in exc.value.info.hint
    assert "free is 150 USDT" in exc.value.info.hint
    assert acct.open_orders() == []
    assert wallet.balance("USDT").free == D("150")
    assert acct.place(_limit(Side.BUY, "100", "1"), D("100"), now=2).order_id == 1


def test_filter_errors_from_f03_come_through() -> None:
    acct, _ = _account({"USDT": "1000"})
    with pytest.raises(DomainError) as exc:
        acct.place(_limit(Side.BUY, "100.001", "1"), D("100"), now=1)
    assert exc.value.info.code == ErrorCode.FILTER_PRICE


def test_unknown_symbol_is_rejected() -> None:
    acct, _ = _account({"USDT": "1000"})
    with pytest.raises(DomainError) as exc:
        acct.place(_limit(Side.BUY, "100", "1", symbol="XYZUSDT"), D("100"), now=1)
    assert exc.value.info.code == ErrorCode.UNKNOWN_SYMBOL


def test_ids_start_at_one_and_default_client_id_is_pt_id() -> None:
    acct, _ = _account({"USDT": "10000"})
    first = acct.place(_limit(Side.BUY, "100", "1"), D("100"), now=1)
    second = acct.place(_limit(Side.BUY, "100", "1"), D("100"), now=2)
    assert (first.order_id, second.order_id) == (1, 2)
    assert first.client_order_id == "pt-1"
    assert acct.order(2) is second


def test_duplicate_open_client_order_id_is_rejected_then_reusable_after_cancel() -> None:
    acct, wallet = _account({"USDT": "10000"})
    acct.place(_limit(Side.BUY, "100", "1", cid="mine"), D("100"), now=1)
    with pytest.raises(DomainError) as exc:
        acct.place(_limit(Side.BUY, "100", "1", cid="mine"), D("100"), now=2)
    assert exc.value.info.code == ErrorCode.DUPLICATE_CLIENT_ORDER_ID
    assert exc.value.info.binance_code == -2010
    acct.cancel(1, now=3)
    assert acct.place(_limit(Side.BUY, "100", "1", cid="mine"), D("100"), now=4).order_id == 2
    _assert_locks_match(acct, wallet)


# AC4: BUY LIMIT 100 qty 2 on BTCUSDT, start USDT 1000, BTC 0, default fees 0.1%.
# Fill 1: 1 BTC at 99.5 as maker. Spend 99.5 USDT, release (100 - 99.5) = 0.5 USDT.
#   Commission in base: 1 * 0.001 = 0.001 BTC, so BTC credited 0.999.
# Fill 2: 1 BTC at 99 as taker. Spend 99 USDT, release (100 - 99) = 1 USDT.
#   Commission 0.001 BTC, so BTC credited 0.999.
# Totals: USDT = 1000 - 99.5 - 99 + 0.5 + 1 = 801.5 free, 0 locked.
#         BTC = 0.999 + 0.999 = 1.998 free, 0 locked. Status FILLED, no lock left.
def test_ac4_buy_limit_two_fills_with_taker_and_maker_fees() -> None:
    acct, wallet = _account({"USDT": "1000"})
    acct.place(_limit(Side.BUY, "100", "2"), D("100"), now=1)
    fill1 = acct.apply_fill(1, D("99.5"), D("1"), is_maker=True, now=2)
    assert fill1.commission == D("0.001")
    assert fill1.commission_asset == "BTC"
    assert acct.order(1).status is OrderStatus.PARTIALLY_FILLED
    assert (wallet.balance("USDT").free, wallet.balance("USDT").locked) == (D("800.5"), D("100"))
    assert (wallet.balance("BTC").free, wallet.balance("BTC").locked) == (D("0.999"), D("0"))

    fill2 = acct.apply_fill(1, D("99"), D("1"), is_maker=False, now=3)
    assert fill2.trade_id == 2
    order = acct.order(1)
    assert order.status is OrderStatus.FILLED
    assert order.executed_qty == D("2")
    assert order.cummulative_quote_qty == D("198.5")
    assert (wallet.balance("USDT").free, wallet.balance("USDT").locked) == (D("801.5"), D("0"))
    assert (wallet.balance("BTC").free, wallet.balance("BTC").locked) == (D("1.998"), D("0"))
    assert acct.locked_by_asset() == {}
    assert [f.trade_id for f in acct.fills()] == [1, 2]


# AC4 (SELL): SELL LIMIT 101 qty 2 on BTCUSDT, start BTC 5 (2 locked by the order), USDT 0.
# Fill 1: 1 BTC at 101 as maker. Credit 101 USDT minus commission 101 * 0.001 = 0.101, so 100.899.
# Fill 2: 1 BTC at 102 as taker. Credit 102 minus 0.102, so 101.898.
# Totals: USDT = 100.899 + 101.898 = 202.797. BTC free 3, locked 0. Status FILLED.
def test_ac4_sell_limit_two_fills_with_quote_commission() -> None:
    acct, wallet = _account({"BTC": "5"})
    acct.place(_limit(Side.SELL, "101", "2"), D("100"), now=1)
    assert (wallet.balance("BTC").free, wallet.balance("BTC").locked) == (D("3"), D("2"))
    acct.apply_fill(1, D("101"), D("1"), is_maker=True, now=2)
    acct.apply_fill(1, D("102"), D("1"), is_maker=False, now=3)
    assert acct.order(1).status is OrderStatus.FILLED
    assert (wallet.balance("USDT").free, wallet.balance("USDT").locked) == (D("202.797"), D("0"))
    assert (wallet.balance("BTC").free, wallet.balance("BTC").locked) == (D("3"), D("0"))
    assert acct.locked_by_asset() == {}


# AC4 (BNB commission): same BUY as above, FeeSchedule(use_bnb=True), BNB price 300 USDT,
# start BNB 1. BNB fee = price * qty * rate * (1 - 0.25) / 300, rounded down to 8 dp.
# Fill 1: 99.5 * 1 * 0.001 * 0.75 / 300 = 0.00024875 BNB.
# Fill 2: 99 * 1 * 0.001 * 0.75 / 300 = 0.0002475 BNB.
# BNB free = 1 - 0.00049625 = 0.99950375. Base is not reduced: BTC = 2 exactly.
# USDT = 1000 - 99.5 - 99 + 0.5 + 1 = 801.5.
def test_ac4_buy_limit_with_bnb_commission() -> None:
    fees = FeeSchedule(use_bnb=True)
    acct, wallet = _account({"USDT": "1000", "BNB": "1"}, fees)
    acct.place(_limit(Side.BUY, "100", "2"), D("100"), now=1)
    f1 = acct.apply_fill(1, D("99.5"), D("1"), True, 2, bnb_quote_price=D("300"))
    f2 = acct.apply_fill(1, D("99"), D("1"), False, 3, bnb_quote_price=D("300"))
    assert (f1.commission, f1.commission_asset) == (D("0.00024875"), "BNB")
    assert (f2.commission, f2.commission_asset) == (D("0.0002475"), "BNB")
    assert acct.order(1).status is OrderStatus.FILLED
    assert (wallet.balance("BNB").free, wallet.balance("BNB").locked) == (
        D("0.99950375"),
        D("0"),
    )
    assert (wallet.balance("BTC").free, wallet.balance("BTC").locked) == (D("2"), D("0"))
    assert (wallet.balance("USDT").free, wallet.balance("USDT").locked) == (D("801.5"), D("0"))


# AC4 (SELL, BNB commission): SELL LIMIT 101 qty 2, start BNB 1, BNB price 300.
# Fill 1 at 101: fee 101 * 0.001 * 0.75 / 300 = 0.0002525 BNB, USDT credited 101 in full.
# Fill 2 at 102: fee 102 * 0.001 * 0.75 / 300 = 0.000255 BNB, USDT credited 102 in full.
# USDT = 203, BNB free = 1 - 0.0002525 - 0.000255 = 0.9994925, BTC free 3.
def test_ac4_sell_limit_with_bnb_commission() -> None:
    acct, wallet = _account({"BTC": "5", "BNB": "1"}, FeeSchedule(use_bnb=True))
    acct.place(_limit(Side.SELL, "101", "2"), D("100"), now=1)
    acct.apply_fill(1, D("101"), D("1"), True, 2, bnb_quote_price=D("300"))
    acct.apply_fill(1, D("102"), D("1"), False, 3, bnb_quote_price=D("300"))
    assert (wallet.balance("USDT").free, wallet.balance("USDT").locked) == (D("203"), D("0"))
    assert (wallet.balance("BNB").free, wallet.balance("BNB").locked) == (
        D("0.9994925"),
        D("0"),
    )
    assert (wallet.balance("BTC").free, wallet.balance("BTC").locked) == (D("3"), D("0"))


def test_ac4_buy_market_quantity_unlocks_buffer_when_filled() -> None:
    # Lock 100 * 2 * 1.05 = 210. Fill 2 at 99 (taker, fee 0.002 BTC): spend 198, lock left 12.
    # FILLED releases the 12 left. USDT free = 1000 - 198 = 802, BTC = 2 - 0.002 = 1.998.
    acct, wallet = _account({"USDT": "1000"})
    acct.place(OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quantity=D("2")), D("100"), 1)
    assert wallet.balance("USDT").locked == D("210")
    acct.apply_fill(1, D("99"), D("2"), is_maker=False, now=2)
    assert acct.order(1).status is OrderStatus.FILLED
    assert (wallet.balance("USDT").free, wallet.balance("USDT").locked) == (D("802"), D("0"))
    assert (wallet.balance("BTC").free, wallet.balance("BTC").locked) == (D("1.998"), D("0"))


def test_fill_beyond_buffer_is_refused_without_changes() -> None:
    acct, wallet = _account({"USDT": "1000"})
    acct.place(OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quantity=D("2")), D("100"), 1)
    with pytest.raises(DomainError) as exc:
        acct.apply_fill(1, D("106"), D("2"), is_maker=False, now=2)  # 212 > 210 locked
    assert exc.value.info.code == ErrorCode.INSUFFICIENT_BALANCE
    assert wallet.balance("USDT").locked == D("210")
    assert acct.order(1).executed_qty == ZERO


def test_fill_quantity_above_remaining_is_refused() -> None:
    acct, _ = _account({"USDT": "1000"})
    acct.place(_limit(Side.BUY, "100", "1"), D("100"), 1)
    with pytest.raises(DomainError):
        acct.apply_fill(1, D("100"), D("1.5"), is_maker=True, now=2)


# AC5: cancel and expire unlock the rest; closed orders raise order_not_open.
def test_cancel_unlocks_the_rest_and_closed_order_is_not_open() -> None:
    acct, wallet = _account({"USDT": "1000"})
    acct.place(_limit(Side.BUY, "100", "2"), D("100"), 1)
    acct.apply_fill(1, D("100"), D("1"), is_maker=True, now=2)
    assert wallet.balance("USDT").locked == D("100")
    order = acct.cancel(1, now=3)
    assert order.status is OrderStatus.CANCELED
    assert (wallet.balance("USDT").free, wallet.balance("USDT").locked) == (D("900"), D("0"))
    with pytest.raises(DomainError) as exc:
        acct.cancel(1, now=4)
    assert exc.value.info.code == ErrorCode.ORDER_NOT_OPEN
    assert exc.value.info.binance_code == -2011
    with pytest.raises(DomainError) as fill_exc:
        acct.apply_fill(1, D("100"), D("1"), is_maker=True, now=5)
    assert fill_exc.value.info.code == ErrorCode.ORDER_NOT_OPEN


def test_expire_unlocks_and_closed_order_cannot_expire_again() -> None:
    acct, wallet = _account({"BTC": "5"})
    acct.place(_limit(Side.SELL, "100", "2"), D("100"), 1)
    order = acct.expire(1, now=2)
    assert order.status is OrderStatus.EXPIRED
    assert wallet.balance("BTC").locked == ZERO
    assert wallet.balance("BTC").free == D("5")
    with pytest.raises(DomainError) as exc:
        acct.expire(1, now=3)
    assert exc.value.info.code == ErrorCode.ORDER_NOT_OPEN


def test_unknown_order_id_is_not_found() -> None:
    acct, _ = _account({"USDT": "1000"})
    with pytest.raises(DomainError) as exc:
        acct.cancel(99, now=1)
    assert exc.value.info.code == ErrorCode.ORDER_NOT_FOUND


def test_cancel_all_by_symbol_only_touches_that_symbol() -> None:
    acct, wallet = _account({"USDT": "1000", "BTC": "5"})
    acct.place(_limit(Side.BUY, "100", "1"), D("100"), 1)
    acct.place(_limit(Side.SELL, "100", "2"), D("100"), 2)
    canceled = acct.cancel_all("BTCUSDT", now=3)
    assert [o.order_id for o in canceled] == [1, 2]
    assert acct.open_orders() == []
    assert wallet.balance("USDT").locked == ZERO
    assert wallet.balance("BTC").locked == ZERO


# AC6: OCO pairs, one shared lock, sibling expiry and cancel of both legs.
def test_oco_buy_pair_shares_one_lock_of_the_larger_need() -> None:
    acct, wallet = _account({"USDT": "1000"})
    above = OrderRequest(
        "BTCUSDT",
        Side.BUY,
        OrderType.STOP_LOSS_LIMIT,
        D("2"),
        price=D("105"),
        stop_price=D("104"),
        time_in_force=GTC,
    )
    below = OrderRequest("BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, D("2"), price=D("95"))
    a, b = acct.place_oco(above, below, D("100"), now=1)
    assert (a.order_id, b.order_id) == (1, 2)
    assert a.order_list_id == b.order_list_id == 1
    assert acct.locked_by_asset() == {"USDT": D("210")}
    assert wallet.balance("USDT").locked == D("210")
    assert wallet.balance("USDT").free == D("790")


def test_oco_sell_pair_is_accepted_and_locks_base() -> None:
    acct, wallet = _account({"BTC": "5"})
    above = OrderRequest("BTCUSDT", Side.SELL, OrderType.LIMIT_MAKER, D("2"), price=D("110"))
    below = OrderRequest("BTCUSDT", Side.SELL, OrderType.STOP_LOSS, D("2"), stop_price=D("90"))
    acct.place_oco(above, below, D("100"), now=1)
    assert wallet.balance("BTC").locked == D("2")
    assert acct.locked_by_asset() == {"BTC": D("2")}


@pytest.mark.parametrize(
    ("above_req", "below_req"),
    [
        (
            OrderRequest("BTCUSDT", Side.SELL, OrderType.STOP_LOSS, D("2"), stop_price=D("110")),
            OrderRequest("BTCUSDT", Side.SELL, OrderType.LIMIT_MAKER, D("2"), price=D("90")),
        ),
        (
            OrderRequest("BTCUSDT", Side.SELL, OrderType.LIMIT_MAKER, D("2"), price=D("110")),
            OrderRequest("BTCUSDT", Side.SELL, OrderType.LIMIT_MAKER, D("2"), price=D("90")),
        ),
        (
            OrderRequest("BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, D("2"), price=D("110")),
            OrderRequest("BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, D("2"), price=D("90")),
        ),
        (
            OrderRequest("BTCUSDT", Side.BUY, OrderType.STOP_LOSS, D("2"), stop_price=D("110")),
            OrderRequest("BTCUSDT", Side.BUY, OrderType.STOP_LOSS, D("2"), stop_price=D("90")),
        ),
    ],
)
def test_wrong_oco_pair_is_rejected_with_order_shape(
    above_req: OrderRequest, below_req: OrderRequest
) -> None:
    acct, wallet = _account({"BTC": "5", "USDT": "1000"})
    with pytest.raises(DomainError) as exc:
        acct.place_oco(above_req, below_req, D("100"), now=1)
    assert exc.value.info.code == ErrorCode.ORDER_SHAPE
    assert exc.value.info.hint is not None
    assert "OCO needs" in exc.value.info.hint
    assert acct.open_orders() == []
    assert wallet.balance("BTC").locked == ZERO


def test_fill_on_one_leg_expires_the_other_and_keeps_the_rest_locked() -> None:
    acct, wallet = _account({"BTC": "5"})
    above = OrderRequest("BTCUSDT", Side.SELL, OrderType.LIMIT_MAKER, D("2"), price=D("110"))
    below = OrderRequest("BTCUSDT", Side.SELL, OrderType.STOP_LOSS, D("2"), stop_price=D("90"))
    acct.place_oco(above, below, D("100"), now=1)
    acct.drain_events()
    acct.apply_fill(1, D("110"), D("1"), is_maker=True, now=2)
    assert acct.order(1).status is OrderStatus.PARTIALLY_FILLED
    assert acct.order(2).status is OrderStatus.EXPIRED
    assert wallet.balance("BTC").locked == D("1")
    assert acct.locked_by_asset() == {"BTC": D("1")}
    acct.apply_fill(1, D("110"), D("1"), is_maker=True, now=3)
    assert acct.order(1).status is OrderStatus.FILLED
    assert wallet.balance("BTC").locked == ZERO
    assert acct.locked_by_asset() == {}


def test_trigger_expires_the_sibling_and_releases_its_share() -> None:
    acct, wallet = _account({"USDT": "1000"})
    above = OrderRequest(
        "BTCUSDT",
        Side.BUY,
        OrderType.STOP_LOSS_LIMIT,
        D("2"),
        price=D("105"),
        stop_price=D("104"),
        time_in_force=GTC,
    )
    below = OrderRequest("BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, D("2"), price=D("95"))
    acct.place_oco(above, below, D("100"), now=1)
    acct.mark_triggered(1, now=2)
    assert acct.order(1).status is OrderStatus.NEW
    assert acct.order(2).status is OrderStatus.EXPIRED
    assert wallet.balance("USDT").locked == D("210")
    assert acct.locked_by_asset() == {"USDT": D("210")}


def test_cancel_one_leg_cancels_both_and_frees_the_lock() -> None:
    acct, wallet = _account({"USDT": "1000"})
    above = OrderRequest(
        "BTCUSDT",
        Side.BUY,
        OrderType.STOP_LOSS_LIMIT,
        D("2"),
        price=D("105"),
        stop_price=D("104"),
        time_in_force=GTC,
    )
    below = OrderRequest("BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, D("2"), price=D("95"))
    acct.place_oco(above, below, D("100"), now=1)
    canceled = acct.cancel(2, now=2)
    assert canceled.status is OrderStatus.CANCELED
    assert acct.order(1).status is OrderStatus.CANCELED
    assert wallet.balance("USDT").locked == ZERO
    assert wallet.balance("USDT").free == D("1000")
    assert acct.locked_by_asset() == {}


# AC8: events in order.
def test_ac8_event_sequence_for_new_partial_fill_fill_cancel_and_expire() -> None:
    acct, _ = _account({"USDT": "1000", "BTC": "5"})
    acct.place(_limit(Side.BUY, "100", "2"), D("100"), 1)
    assert _types(acct.drain_events()) == [EventType.ORDER_NEW, EventType.BALANCE]

    acct.apply_fill(1, D("100"), D("1"), is_maker=True, now=2)
    partial = acct.drain_events()
    assert _types(partial) == [
        EventType.TRADE,
        EventType.ORDER_PARTIALLY_FILLED,
        EventType.BALANCE,
        EventType.BALANCE,
    ]
    assert partial[0].data["trade_id"] == "1"
    assert partial[0].data["price"] == "100"
    assert partial[1].order_id == 1

    acct.apply_fill(1, D("100"), D("1"), is_maker=True, now=3)
    assert _types(acct.drain_events()) == [
        EventType.TRADE,
        EventType.ORDER_FILLED,
        EventType.BALANCE,
        EventType.BALANCE,
    ]

    acct.place(_limit(Side.BUY, "100", "1"), D("100"), 4)
    acct.drain_events()
    acct.cancel(2, now=5)
    assert _types(acct.drain_events()) == [EventType.ORDER_CANCELED, EventType.BALANCE]

    acct.place(_limit(Side.BUY, "100", "1"), D("100"), 6)
    acct.drain_events()
    acct.expire(3, now=7)
    assert _types(acct.drain_events()) == [EventType.ORDER_EXPIRED, EventType.BALANCE]


def test_history_and_open_orders_reflect_status() -> None:
    acct, _ = _account({"USDT": "1000"})
    acct.place(_limit(Side.BUY, "100", "1"), D("100"), 1)
    acct.place(_limit(Side.BUY, "100", "1"), D("100"), 2)
    acct.cancel(1, now=3)
    assert [o.order_id for o in acct.open_orders()] == [2]
    history: list[Order] = acct.history()
    assert [o.order_id for o in history] == [1]
    assert all(o.source is OrderSource.LLM for o in acct.open_orders())


# AC7: seeded random sequence, invariant checked after every operation.
def _random_price(rng: random.Random, symbol: str, lo: int, hi: int) -> Decimal:
    info = SYMBOLS[symbol]
    mid = D("100") if symbol == "BTCUSDT" else D("0.05")
    return round_price(mid * D(rng.randint(lo, hi)) / D(100), info.price_filter)


def _random_qty(rng: random.Random, symbol: str) -> Decimal:
    info = SYMBOLS[symbol]
    if symbol == "ETHBTC":
        raw = D(rng.randint(100, 2000)) / D(10000)
    else:
        raw = D(rng.randint(10000, 100000)) / D(100000)
    return round_qty(raw, info.lot_size)


def _random_place(rng: random.Random, acct: Account, symbol: str, now: int) -> None:
    mid = D("100") if symbol == "BTCUSDT" else D("0.05")
    side = Side.BUY if rng.randint(0, 1) == 0 else Side.SELL
    qty = _random_qty(rng, symbol)
    kind = ["LIMIT", "LIMIT_MAKER", "MARKET", "STOP_LOSS", "STOP_LOSS_LIMIT", "TAKE_PROFIT_LIMIT"][
        rng.randint(0, 5)
    ]
    price = _random_price(rng, symbol, 90, 110)
    stop = _random_price(rng, symbol, 92, 108)
    if kind == "LIMIT":
        req = OrderRequest(symbol, side, OrderType.LIMIT, qty, price=price, time_in_force=GTC)
    elif kind == "LIMIT_MAKER":
        req = OrderRequest(symbol, side, OrderType.LIMIT_MAKER, qty, price=price)
    elif kind == "MARKET":
        req = OrderRequest(symbol, side, OrderType.MARKET, quantity=qty)
    elif kind == "STOP_LOSS":
        req = OrderRequest(symbol, side, OrderType.STOP_LOSS, qty, stop_price=stop)
    else:
        req = OrderRequest(
            symbol, side, OrderType[kind], qty, price=price, stop_price=stop, time_in_force=GTC
        )
    acct.place(req, mid, now)


def _random_oco(rng: random.Random, acct: Account, symbol: str, now: int) -> None:
    mid = D("100") if symbol == "BTCUSDT" else D("0.05")
    qty = _random_qty(rng, symbol)
    if rng.randint(0, 1) == 0:
        above = OrderRequest(
            symbol,
            Side.SELL,
            OrderType.LIMIT_MAKER,
            qty,
            price=_random_price(rng, symbol, 105, 115),
        )
        below = OrderRequest(
            symbol,
            Side.SELL,
            OrderType.STOP_LOSS,
            qty,
            stop_price=_random_price(rng, symbol, 85, 95),
        )
    else:
        above = OrderRequest(
            symbol,
            Side.BUY,
            OrderType.STOP_LOSS_LIMIT,
            qty,
            price=_random_price(rng, symbol, 106, 110),
            stop_price=_random_price(rng, symbol, 104, 106),
            time_in_force=GTC,
        )
        below = OrderRequest(
            symbol, Side.BUY, OrderType.LIMIT_MAKER, qty, price=_random_price(rng, symbol, 88, 94)
        )
    acct.place_oco(above, below, mid, now)


def _random_fill(rng: random.Random, acct: Account, now: int) -> None:
    candidates = acct.open_orders()
    if not candidates:
        return
    order = candidates[rng.randint(0, len(candidates) - 1)]
    info = SYMBOLS[order.symbol]
    remaining = order.orig_qty - order.executed_qty
    fraction = D(rng.randint(10, 100)) / D(100)
    qty = round_qty(remaining * fraction, info.lot_size)
    if qty <= ZERO:
        return
    if order.price is None:
        price = D("100") if order.symbol == "BTCUSDT" else D("0.05")
    elif order.side is Side.BUY and rng.randint(0, 1) == 0:
        price = round_price(order.price * D("0.99"), info.price_filter)
    else:
        price = order.price
    acct.apply_fill(order.order_id, price, qty, rng.randint(0, 1) == 1, now, D("300"))


def _random_close(rng: random.Random, acct: Account, now: int, action: str) -> None:
    candidates = acct.open_orders()
    if not candidates:
        return
    order = candidates[rng.randint(0, len(candidates) - 1)]
    if action == "cancel":
        acct.cancel(order.order_id, now)
    elif action == "expire":
        acct.expire(order.order_id, now)
    else:
        acct.mark_triggered(order.order_id, now)


def test_ac7_seeded_random_operations_keep_locks_consistent() -> None:
    rng = random.Random(42)
    acct, wallet = _account(
        {"USDT": "100000", "BTC": "20", "ETH": "500", "BNB": "10"},
        FeeSchedule(use_bnb=True),
    )
    ops = ["place", "place", "place", "oco", "fill", "fill", "fill", "cancel", "expire", "trigger"]
    counts = {"ok": 0, "rejected": 0, "oco": 0, "fill": 0}
    for step in range(200):
        now = step + 1
        op = ops[rng.randint(0, len(ops) - 1)]
        symbol = "BTCUSDT" if rng.randint(0, 1) == 0 else "ETHBTC"
        try:
            if op == "place":
                _random_place(rng, acct, symbol, now)
            elif op == "oco":
                _random_oco(rng, acct, symbol, now)
                counts["oco"] += 1
            elif op == "fill":
                _random_fill(rng, acct, now)
                counts["fill"] += 1
            else:
                _random_close(rng, acct, now, op)
            counts["ok"] += 1
        except DomainError:
            counts["rejected"] += 1
        _assert_locks_match(acct, wallet)
        acct.drain_events()
    assert counts["ok"] > 100
    assert counts["fill"] > 10
    assert counts["oco"] > 5
    acct.cancel_all(None, now=1000)
    _assert_locks_match(acct, wallet)
    assert acct.open_orders() == []
    assert acct.locked_by_asset() == {}


# Fix round 1, BUG-1: the filled OCO leg must not see its sibling's share during settlement.
def test_oco_full_fill_with_exact_lock_succeeds_and_expires_sibling_in_order() -> None:
    acct, wallet = _account({"BTC": "0.1"})
    above = OrderRequest("BTCUSDT", Side.SELL, OrderType.LIMIT_MAKER, D("0.1"), price=D("70000"))
    below = OrderRequest(
        "BTCUSDT",
        Side.SELL,
        OrderType.STOP_LOSS_LIMIT,
        D("0.1"),
        price=D("54900"),
        stop_price=D("55000"),
        time_in_force=GTC,
    )
    acct.place_oco(above, below, D("60000"), now=1)
    acct.drain_events()
    acct.apply_fill(1, D("70000"), D("0.1"), is_maker=True, now=2)
    assert acct.order(1).status is OrderStatus.FILLED
    assert acct.order(2).status is OrderStatus.EXPIRED
    assert wallet.balance("BTC") == Balance("BTC", D("0"), D("0"))
    assert acct.locked_by_asset() == {}
    types = _types(acct.drain_events())
    assert types[:3] == [EventType.TRADE, EventType.ORDER_FILLED, EventType.ORDER_EXPIRED]


def test_oco_buy_full_fill_of_lower_leg_releases_upper_share() -> None:
    acct, wallet = _account({"USDT": "10000"})
    above = OrderRequest(
        "BTCUSDT",
        Side.BUY,
        OrderType.STOP_LOSS_LIMIT,
        D("0.1"),
        price=D("65100"),
        stop_price=D("65000"),
        time_in_force=GTC,
    )
    below = OrderRequest("BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, D("0.1"), price=D("58000"))
    acct.place_oco(above, below, D("60000"), now=1)
    acct.apply_fill(2, D("58000"), D("0.1"), is_maker=True, now=2)
    assert acct.order(2).status is OrderStatus.FILLED
    assert acct.order(1).status is OrderStatus.EXPIRED
    assert wallet.balance("USDT") == Balance("USDT", D("4200"), D("0"))
    assert acct.locked_by_asset() == {}


def test_refused_oco_fill_changes_nothing() -> None:
    acct, wallet = _account({"BTC": "0.2"})
    above = OrderRequest("BTCUSDT", Side.SELL, OrderType.LIMIT_MAKER, D("0.1"), price=D("70000"))
    below = OrderRequest(
        "BTCUSDT",
        Side.SELL,
        OrderType.STOP_LOSS,
        D("0.1"),
        stop_price=D("55000"),
    )
    acct.place_oco(above, below, D("60000"), now=1)
    before_wallet = wallet.balances()
    before_locks = acct.locked_by_asset()
    with pytest.raises(DomainError) as exc:
        acct.apply_fill(1, D("70000"), D("0.5"), is_maker=True, now=2)  # more than 0.1 left
    assert exc.value.info.code == ErrorCode.ORDER_SHAPE
    assert acct.order(1).status is OrderStatus.NEW
    assert acct.order(1).executed_qty == ZERO
    assert acct.order(2).status is OrderStatus.NEW
    assert wallet.balances() == before_wallet
    assert acct.locked_by_asset() == before_locks
    assert acct.fills() == []


# Fix round 1, GAP-1: BUY MARKET with quote_order_qty spends up to the remaining quote.
def test_quote_market_buy_fills_up_to_quote_and_releases_leftover() -> None:
    acct, wallet = _account({"USDT": "10000"})
    o = acct.place(
        OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("1000")),
        D("60000"),
        1,
    )
    acct.apply_fill(o.order_id, D("59000"), D("0.016"), is_maker=False, now=2)  # costs 944
    assert acct.order(o.order_id).status is OrderStatus.PARTIALLY_FILLED
    assert wallet.balance("USDT") == Balance("USDT", D("9000"), D("56"))
    # Remaining quote 56. Qty = floor(56 / 59000) = 0.00094 costs 55.46.
    acct.apply_fill(o.order_id, D("59000"), D("0.00094"), is_maker=False, now=3)
    # Remaining 0.54 is below one lot at 59000 (0.59), so the order is FILLED.
    assert acct.order(o.order_id).status is OrderStatus.FILLED
    assert wallet.balance("USDT") == Balance("USDT", D("9000.54"), D("0"))
    assert acct.locked_by_asset() == {}


def test_quote_market_buy_fill_beyond_remaining_quote_is_refused() -> None:
    acct, wallet = _account({"USDT": "10000"})
    o = acct.place(
        OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("1000")),
        D("60000"),
        1,
    )
    acct.apply_fill(o.order_id, D("59000"), D("0.016"), is_maker=False, now=2)
    before = wallet.balances()
    with pytest.raises(DomainError) as exc:
        acct.apply_fill(o.order_id, D("59000"), D("0.001"), is_maker=False, now=3)  # 59 > 56
    assert exc.value.info.code == ErrorCode.INSUFFICIENT_BALANCE
    assert wallet.balances() == before
    assert acct.order(o.order_id).executed_qty == D("0.016")


def test_quote_market_buy_may_fill_more_than_the_estimated_qty_within_the_quote() -> None:
    acct, wallet = _account({"USDT": "10000"})
    o = acct.place(
        OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("1000")),
        D("60000"),
        1,
    )
    assert o.orig_qty == D("0.01666")
    acct.apply_fill(o.order_id, D("50000"), D("0.02"), is_maker=False, now=2)  # costs exactly 1000
    assert o.status is OrderStatus.FILLED
    assert o.executed_qty == D("0.02")
    assert wallet.balance("USDT") == Balance("USDT", D("9000"), D("0"))
