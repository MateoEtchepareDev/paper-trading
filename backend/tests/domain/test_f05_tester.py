"""Independent tester checks for F05 (account, wallets). Hand-worked numbers, not the builder's."""

import random
from decimal import Decimal as D
from typing import Any

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.events import EventType
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.wallet import Wallet, WalletKind, Wallets
from papertrading.domain.models import (
    Balance,
    OrderRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

from .fixtures import BNBUSDT, BTCUSDT, ETHBTC

GTC = TimeInForce.GTC


def _acct(balances, fees=None, symbols=None, owner_id=None):
    syms = symbols or {"BTCUSDT": BTCUSDT, "BNBUSDT": BNBUSDT, "ETHBTC": ETHBTC}
    wallet = Wallet({k: D(v) for k, v in balances.items()})
    return Account(wallet, syms, fees or FeeSchedule(), owner_id=owner_id), wallet


def _limit(side, qty, price, sym="BTCUSDT", cid=None):
    return OrderRequest(
        symbol=sym,
        side=side,
        type=OrderType.LIMIT,
        quantity=D(qty),
        price=D(price),
        time_in_force=GTC,
        client_order_id=cid,
    )


def _invariant(acct, wallet, assets):
    locked = acct.locked_by_asset()
    for asset in assets:
        assert wallet.balance(asset).locked == locked.get(asset, D("0")), asset


def _limit_only_locks(acct):
    """Independent lock computation, valid only when every open order is plain LIMIT/LIMIT_MAKER."""
    out: dict[str, D] = {}
    for o in acct.open_orders():
        left = o.orig_qty - o.executed_qty
        if o.side is Side.BUY:
            assert o.price is not None
            asset = "USDT" if o.symbol.endswith("USDT") else "BTC"
            amt = o.price * left
        else:
            asset, amt = ("BTC" if o.symbol == "BTCUSDT" else "ETH"), left
        out[asset] = out.get(asset, D("0")) + amt
    return out


# ---------------------------------------------------------------- AC1 wallet


def test_ac1_wallet_ops_hand_worked():
    w = Wallet({"USDT": D("100")})
    w.credit("USDT", D("50"))  # 150 free
    w.debit_free("USDT", D("30"))  # 120 free
    w.lock("USDT", D("20"))  # 100 free, 20 locked
    w.unlock("USDT", D("5"))  # 105 free, 15 locked
    w.debit_locked("USDT", D("15"))  # 0 locked
    assert w.balance("USDT") == Balance("USDT", D("105"), D("0"))


def test_ac1_overdraw_raises_and_changes_nothing():
    w = Wallet({"USDT": D("100")})
    w.lock("USDT", D("40"))  # 60 free, 40 locked
    for op in (
        lambda: w.debit_free("USDT", D("61")),
        lambda: w.lock("USDT", D("61")),
        lambda: w.unlock("USDT", D("41")),
        lambda: w.debit_locked("USDT", D("41")),
        lambda: w.credit("USDT", D("-1")),
        lambda: w.debit_free("USDT", D("0")),
    ):
        with pytest.raises(DomainError):
            op()
        assert w.balance("USDT") == Balance("USDT", D("60"), D("40"))
    with pytest.raises(DomainError) as exc:
        w.debit_free("USDT", D("61"))
    assert exc.value.info.code == "insufficient_balance"


def test_ac1_unknown_asset_is_zero():
    assert Wallet().balance("XYZ") == Balance("XYZ", D("0"), D("0"))


# ---------------------------------------------------------------- AC2 wallets


def test_ac2_transfer_spot_futures():
    ws = Wallets({"USDT": D("10000")})
    ws.transfer("USDT", D("500"), WalletKind.SPOT, WalletKind.FUTURES)
    assert ws.spot.balance("USDT").free == D("9500")
    assert ws.futures.balance("USDT").free == D("500")
    ws.transfer("USDT", D("200"), WalletKind.FUTURES, WalletKind.SPOT)
    assert ws.spot.balance("USDT").free == D("9700")
    assert ws.futures.balance("USDT").free == D("300")
    with pytest.raises(DomainError):
        ws.transfer("USDT", D("301"), WalletKind.FUTURES, WalletKind.SPOT)
    assert ws.futures.balance("USDT").free == D("300")
    with pytest.raises(DomainError):
        ws.transfer("USDT", D("1"), WalletKind.SPOT, WalletKind.SPOT)


def test_ac2_reserve_release_two_owners():
    ws = Wallets({"USDT": D("10000")})
    ws.reserve("bot1", {"USDT": D("1000")})
    ws.reserve("bot2", {"USDT": D("2000")})
    assert ws.spot.balance("USDT").free == D("7000")
    assert ws.reserved("bot1").balance("USDT").free == D("1000")
    with pytest.raises(DomainError) as exc:
        ws.reserve("bot1", {"USDT": D("1")})
    assert exc.value.info.code == "reservation_exists"
    with pytest.raises(DomainError):
        ws.reserve("bot3", {"USDT": D("999999")})
    assert ws.spot.balance("USDT").free == D("7000")
    moved = ws.release("bot2")
    assert moved == {"USDT": D("2000")}
    assert ws.spot.balance("USDT").free == D("9000")
    with pytest.raises(DomainError) as exc:
        ws.reserved("bot2")
    assert exc.value.info.code == "reservation_not_found"


def test_ac2_reset_refuses_with_reservation():
    ws = Wallets({"USDT": D("10000")})
    ws.reserve("bot1", {"USDT": D("1000")})
    with pytest.raises(DomainError) as exc:
        ws.reset({"USDT": D("5")})
    assert exc.value.info.code == "reservation_exists"
    assert ws.spot.balance("USDT").free == D("9000")


# ---------------------------------------------------------------- Probe 1 / AC4 hand-worked


def test_probe1_buy_limit_two_fills_default_fees_hand_worked():
    acct, w = _acct({"USDT": "10000"})
    o = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    assert w.balance("USDT") == Balance("USDT", D("4000"), D("6000"))
    # fill 1: taker 0.04 @ 59900 -> spend 2396, unlock 2400-2396=4, BTC fee 0.00004
    acct.apply_fill(o.order_id, D("59900"), D("0.04"), False, 2)
    assert w.balance("USDT") == Balance("USDT", D("4004"), D("3600"))
    assert w.balance("BTC").free == D("0.03996")
    # fill 2: maker 0.06 @ 60000 -> spend 3600, BTC fee 0.00006
    acct.apply_fill(o.order_id, D("60000"), D("0.06"), True, 3)
    assert w.balance("USDT") == Balance("USDT", D("4004"), D("0"))
    assert w.balance("BTC") == Balance("BTC", D("0.0999"), D("0"))
    assert o.status is OrderStatus.FILLED
    assert o.executed_qty == D("0.1")
    assert o.cummulative_quote_qty == D("5996")
    assert acct.locked_by_asset() == {}
    fills = acct.fills()
    assert [f.commission for f in fills] == [D("0.00004"), D("0.00006")]
    assert all(f.commission_asset == "BTC" for f in fills)
    _invariant(acct, w, ["USDT", "BTC"])


def test_probe1_released_difference_is_4_usdt():
    acct, w = _acct({"USDT": "10000"})
    o = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    acct.apply_fill(o.order_id, D("59900"), D("0.04"), False, 2)
    assert w.balance("USDT").free - D("4000") == D("4")


# ---------------------------------------------------------------- Probe 2 BNB commission


def test_probe2_buy_limit_bnb_commission_hand_worked():
    acct, w = _acct({"USDT": "10000", "BNB": "1"}, fees=FeeSchedule(use_bnb=True))
    o = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    # fill 1: taker, 59900*0.04 = 2396; bnb fee = 2396*0.001*0.75/600 = 0.002995
    acct.apply_fill(o.order_id, D("59900"), D("0.04"), False, 2, bnb_quote_price=D("600"))
    # fill 2: maker, 3600*0.001*0.75/600 = 0.0045
    acct.apply_fill(o.order_id, D("60000"), D("0.06"), True, 3, bnb_quote_price=D("600"))
    assert w.balance("BTC") == Balance("BTC", D("0.1"), D("0"))  # credited in full
    assert w.balance("BNB") == Balance("BNB", D("0.992505"), D("0"))
    assert w.balance("USDT") == Balance("USDT", D("4004"), D("0"))
    assert [f.commission_asset for f in acct.fills()] == ["BNB", "BNB"]
    assert [f.commission for f in acct.fills()] == [D("0.002995"), D("0.0045")]
    assert o.status is OrderStatus.FILLED
    _invariant(acct, w, ["USDT", "BTC", "BNB"])


def test_probe2_bnb_fee_rounds_down_to_8dp():
    acct, _w = _acct({"USDT": "10000", "BNB": "1"}, fees=FeeSchedule(use_bnb=True))
    o = acct.place(_limit(Side.BUY, "0.1", "61000"), D("61000"), 1)
    # 60000.37 * 0.00013 = 7.8000481 quote; * 0.001 * 0.75 / 600 = 0.00000975060... -> 0.00000975
    acct.apply_fill(o.order_id, D("60000.37"), D("0.00013"), True, 2, bnb_quote_price=D("600"))
    assert acct.fills()[0].commission == D("0.00000975")
    assert acct.fills()[0].commission_asset == "BNB"


def test_probe2_no_bnb_falls_back_to_base_fee():
    acct, w = _acct({"USDT": "10000"}, fees=FeeSchedule(use_bnb=True))
    o = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    acct.apply_fill(o.order_id, D("60000"), D("0.1"), True, 2, bnb_quote_price=D("600"))
    assert acct.fills()[0].commission_asset == "BTC"
    assert w.balance("BTC") == Balance("BTC", D("0.0999"), D("0"))


# ---------------------------------------------------------------- Probe 3 BNBUSDT


def test_probe3_bnb_buy_with_bnb_fee_no_double_charge():
    acct, w = _acct({"USDT": "10000", "BNB": "2"}, fees=FeeSchedule(use_bnb=True))
    o = acct.place(_limit(Side.BUY, "1", "600", sym="BNBUSDT"), D("600"), 1)
    acct.apply_fill(o.order_id, D("600"), D("1"), True, 2, bnb_quote_price=D("600"))
    # BNB route: fee 600*1*0.001*0.75/600 = 0.00075 BNB taken from free BNB; base credited in full
    assert w.balance("BNB") == Balance("BNB", D("2.99925"), D("0"))
    assert w.balance("USDT") == Balance("USDT", D("9400"), D("0"))
    _invariant(acct, w, ["USDT", "BNB"])


def test_probe3_bnb_buy_without_bnb_balance_pays_base():
    acct, w = _acct({"USDT": "10000"}, fees=FeeSchedule(use_bnb=True))
    o = acct.place(_limit(Side.BUY, "1", "600", sym="BNBUSDT"), D("600"), 1)
    acct.apply_fill(o.order_id, D("600"), D("1"), True, 2, bnb_quote_price=D("600"))
    # base fee 1*0.001 = 0.001 BNB, total BNB 0.999
    assert w.balance("BNB") == Balance("BNB", D("0.999"), D("0"))


def test_probe3_bnb_sell_with_bnb_fee_no_double_charge():
    acct, w = _acct({"BNB": "2"}, fees=FeeSchedule(use_bnb=True))
    o = acct.place(_limit(Side.SELL, "1", "600", sym="BNBUSDT"), D("600"), 1)
    assert w.balance("BNB") == Balance("BNB", D("1"), D("1"))
    acct.apply_fill(o.order_id, D("600"), D("1"), True, 2, bnb_quote_price=D("600"))
    # sold 1 BNB (locked), fee 0.00075 BNB from free BNB, quote credited in full 600
    assert w.balance("BNB") == Balance("BNB", D("0.99925"), D("0"))
    assert w.balance("USDT") == Balance("USDT", D("600"), D("0"))
    _invariant(acct, w, ["USDT", "BNB"])


# ---------------------------------------------------------------- Probe 4 MARKET qty


def test_probe4_market_buy_quantity_locks_5pct_and_releases_leftover():
    acct, w = _acct({"USDT": "10000"})
    o = acct.place(
        OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quantity=D("0.1")), D("60000"), 1
    )
    assert w.balance("USDT") == Balance("USDT", D("3700"), D("6300"))
    acct.apply_fill(o.order_id, D("60500"), D("0.1"), False, 2)
    assert o.status is OrderStatus.FILLED
    # spend 6050, leftover 250 unlocked on FILLED
    assert w.balance("USDT") == Balance("USDT", D("3950"), D("0"))
    assert w.balance("BTC") == Balance("BTC", D("0.0999"), D("0"))
    _invariant(acct, w, ["USDT", "BTC"])


# ---------------------------------------------------------------- Probe 5 MARKET quote_order_qty


def test_probe5_market_quote_order_qty_lock_and_orig_qty():
    acct, w = _acct({"USDT": "10000"})
    o = acct.place(
        OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("1000")),
        D("60000"),
        1,
    )
    assert w.balance("USDT") == Balance("USDT", D("9000"), D("1000"))
    # orig_qty = floor(1000/60000 = 0.016666..., step 0.00001) = 0.01666 ; locks 1000 quote
    assert o.orig_quote_order_qty == D("1000")
    assert o.orig_qty == D("0.01666")


def test_probe5_quote_order_fill_at_reference_price_releases_nothing_and_finishes():
    acct, w = _acct({"USDT": "10000"})
    o = acct.place(
        OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("1000")),
        D("60000"),
        1,
    )
    acct.apply_fill(o.order_id, D("60000"), o.orig_qty, False, 2)
    assert o.status is OrderStatus.FILLED
    assert w.balance("USDT").locked == D("0")


def test_probe5_quote_order_fill_above_reference_spends_at_most_quote():
    # Expectation: an order that locked 1000 USDT must never spend more than 1000 USDT.
    acct, w = _acct({"USDT": "10000"})
    o = acct.place(
        OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("1000")),
        D("60000"),
        1,
    )
    # GAP-1: cap is the remaining quote. 1000 / 60500 floors to 0.01652, which costs 999.46.
    acct.apply_fill(o.order_id, D("60500"), D("0.01652"), False, 2)
    assert w.balance("USDT").locked == D("0")
    assert w.balance("USDT").free >= D("9000")


# ---------------------------------------------------------------- Probe 6 OCO


def _sell_oco(acct, qty="0.1"):
    above = OrderRequest(
        "BTCUSDT", Side.SELL, OrderType.LIMIT_MAKER, quantity=D(qty), price=D("70000")
    )
    below = OrderRequest(
        "BTCUSDT",
        Side.SELL,
        OrderType.STOP_LOSS_LIMIT,
        quantity=D(qty),
        price=D("54900"),
        stop_price=D("55000"),
        time_in_force=GTC,
    )
    return acct.place_oco(above, below, D("60000"), 1)


def test_probe6_sell_oco_single_lock():
    acct, w = _acct({"BTC": "0.1"})
    up, lo = _sell_oco(acct)
    assert w.balance("BTC") == Balance("BTC", D("0"), D("0.1"))
    assert up.order_list_id == lo.order_list_id
    _invariant(acct, w, ["BTC"])


def test_probe6_sell_oco_partial_fill_above_expires_below_and_keeps_rest_locked():
    acct, w = _acct({"BTC": "0.1"})
    up, lo = _sell_oco(acct)
    acct.apply_fill(up.order_id, D("70000"), D("0.04"), True, 2)
    assert up.status is OrderStatus.PARTIALLY_FILLED
    assert lo.status is OrderStatus.EXPIRED
    assert w.balance("BTC") == Balance("BTC", D("0"), D("0.06"))
    assert w.balance("USDT") == Balance("USDT", D("2797.2"), D("0"))
    acct.cancel(up.order_id, 3)
    assert w.balance("BTC") == Balance("BTC", D("0.06"), D("0"))
    _invariant(acct, w, ["BTC"])


def test_probe6_sell_oco_full_fill_above_expires_below_and_unlocks_all():
    acct, w = _acct({"BTC": "0.1"})
    up, lo = _sell_oco(acct)
    acct.apply_fill(up.order_id, D("70000"), D("0.1"), True, 2)
    assert up.status is OrderStatus.FILLED
    assert lo.status is OrderStatus.EXPIRED
    assert w.balance("BTC") == Balance("BTC", D("0"), D("0"))
    assert acct.locked_by_asset() == {}


def test_probe6_sell_oco_trigger_below_expires_above():
    acct, w = _acct({"BTC": "0.1"})
    up, lo = _sell_oco(acct)
    acct.mark_triggered(lo.order_id, 2)
    # spec: a trigger expires the sibling only; the triggered leg stays open and keeps the lock
    assert up.status is OrderStatus.EXPIRED
    assert lo.status is OrderStatus.NEW
    assert w.balance("BTC") == Balance("BTC", D("0"), D("0.1"))
    assert acct.locked_by_asset() == {"BTC": D("0.1")}


def test_probe6_sell_oco_cancel_one_leg_cancels_both():
    acct, w = _acct({"BTC": "0.1"})
    up, lo = _sell_oco(acct)
    acct.cancel(lo.order_id, 2)
    assert up.status is OrderStatus.CANCELED
    assert lo.status is OrderStatus.CANCELED
    assert w.balance("BTC") == Balance("BTC", D("0.1"), D("0"))
    assert acct.locked_by_asset() == {}


def test_probe6_buy_oco_single_lock_is_max_and_partial_below_fill():
    acct, w = _acct({"USDT": "10000"})
    above = OrderRequest(
        "BTCUSDT",
        Side.BUY,
        OrderType.STOP_LOSS_LIMIT,
        quantity=D("0.1"),
        price=D("65100"),
        stop_price=D("65000"),
        time_in_force=GTC,
    )
    below = OrderRequest(
        "BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, quantity=D("0.1"), price=D("58000")
    )
    up, lo = acct.place_oco(above, below, D("60000"), 1)
    assert w.balance("USDT") == Balance("USDT", D("3490"), D("6510"))  # max(6510, 5800)
    acct.apply_fill(lo.order_id, D("58000"), D("0.05"), True, 2)
    assert up.status is OrderStatus.EXPIRED
    assert w.balance("USDT").locked == D("2900")
    assert acct.locked_by_asset() == {"USDT": D("2900")}


def test_probe6_buy_oco_full_fill_below_expires_above():
    acct, w = _acct({"USDT": "10000"})
    above = OrderRequest(
        "BTCUSDT",
        Side.BUY,
        OrderType.STOP_LOSS_LIMIT,
        quantity=D("0.1"),
        price=D("65100"),
        stop_price=D("65000"),
        time_in_force=GTC,
    )
    below = OrderRequest(
        "BTCUSDT", Side.BUY, OrderType.LIMIT_MAKER, quantity=D("0.1"), price=D("58000")
    )
    up, lo = acct.place_oco(above, below, D("60000"), 1)
    acct.apply_fill(lo.order_id, D("58000"), D("0.1"), True, 2)
    assert lo.status is OrderStatus.FILLED
    assert up.status is OrderStatus.EXPIRED
    assert w.balance("USDT") == Balance("USDT", D("4200"), D("0"))
    assert acct.locked_by_asset() == {}


@pytest.mark.parametrize(
    "above_type,below_type,side",
    [
        (OrderType.STOP_LOSS, OrderType.STOP_LOSS_LIMIT, Side.SELL),
        (OrderType.LIMIT_MAKER, OrderType.LIMIT_MAKER, Side.SELL),
        (OrderType.LIMIT_MAKER, OrderType.STOP_LOSS, Side.BUY),
        (OrderType.STOP_LOSS, OrderType.STOP_LOSS, Side.BUY),
    ],
)
def test_probe7_wrong_oco_pairs_rejected_without_lock(above_type, below_type, side):
    acct, w = _acct({"BTC": "1", "USDT": "100000"})

    def leg(t: OrderType) -> OrderRequest:
        kw: dict[str, Any] = {"quantity": D("0.1")}
        if t is OrderType.LIMIT_MAKER:
            kw["price"] = D("70000") if side is Side.SELL else D("58000")
        elif t is OrderType.STOP_LOSS:
            kw["stop_price"] = D("55000") if side is Side.SELL else D("65000")
        else:
            kw["stop_price"] = D("55000") if side is Side.SELL else D("65000")
            kw["price"] = D("54900") if side is Side.SELL else D("65100")
            kw["time_in_force"] = GTC
        return OrderRequest("BTCUSDT", side, t, **kw)

    with pytest.raises(DomainError) as exc:
        acct.place_oco(leg(above_type), leg(below_type), D("60000"), 1)
    assert exc.value.info.code == "order_shape"
    assert acct.open_orders() == []
    assert w.balance("BTC").locked == D("0")


# ---------------------------------------------------------------- Probe 8 insufficient


def test_probe8_insufficient_balance_stores_nothing():
    acct, w = _acct({"USDT": "100"})
    with pytest.raises(DomainError) as exc:
        acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    info = exc.value.info
    assert info.code == "insufficient_balance"
    assert info.hint is not None
    assert "6000" in info.hint and "100" in info.hint and "USDT" in info.hint
    assert w.balance("USDT") == Balance("USDT", D("100"), D("0"))
    assert acct.open_orders() == []
    assert acct.history() == []
    assert acct.drain_events() == []
    # next id is still 1
    o = acct.place(_limit(Side.BUY, "0.001", "60000"), D("60000"), 2)
    assert o.order_id == 1


# ---------------------------------------------------------------- Probe 9 duplicate cid


def test_probe9_duplicate_client_order_id_rejected_then_reusable_after_close():
    acct, w = _acct({"USDT": "100000"})
    a = acct.place(_limit(Side.BUY, "0.1", "60000", cid="abc"), D("60000"), 1)
    with pytest.raises(DomainError) as exc:
        acct.place(_limit(Side.BUY, "0.1", "60000", cid="abc"), D("60000"), 2)
    assert exc.value.info.code == "duplicate_client_order_id"
    assert exc.value.info.binance_code == -2010
    assert w.balance("USDT") == Balance("USDT", D("94000"), D("6000"))  # no second lock
    acct.cancel(a.order_id, 3)
    b = acct.place(_limit(Side.BUY, "0.1", "60000", cid="abc"), D("60000"), 4)
    assert b.client_order_id == "abc"


def test_probe9_default_client_order_id():
    acct, _ = _acct({"USDT": "100000"})
    o = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    assert o.client_order_id == "pt-1"


# ---------------------------------------------------------------- Probe 10 wallets + account


def test_probe10_reserved_wallet_lifecycle():
    ws = Wallets({"USDT": D("10000")})
    sub = ws.reserve("bot1", {"USDT": D("1000")})
    acct = Account(sub, {"BTCUSDT": BTCUSDT}, FeeSchedule(), owner_id="bot1")
    o = acct.place(_limit(Side.BUY, "0.01", "60000"), D("60000"), 1)
    assert sub.balance("USDT") == Balance("USDT", D("400"), D("600"))
    with pytest.raises(DomainError) as exc:
        ws.release("bot1")
    assert exc.value.info.code == "reservation_has_locked_funds"
    assert ws.spot.balance("USDT").free == D("9000")
    acct.cancel(o.order_id, 2)
    assert sub.balance("USDT") == Balance("USDT", D("1000"), D("0"))
    moved = ws.release("bot1")
    assert moved == {"USDT": D("1000")}
    assert ws.spot.balance("USDT") == Balance("USDT", D("10000"), D("0"))
    with pytest.raises(DomainError):
        ws.reserved("bot1")


# ---------------------------------------------------------------- Probe 11 overfill + AC5 + AC8


def test_probe11_overfill_rejected_and_changes_nothing():
    acct, w = _acct({"USDT": "10000"})
    o = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    acct.drain_events()
    before = (w.balance("USDT"), w.balance("BTC"), o.executed_qty, o.status)
    with pytest.raises(DomainError):
        acct.apply_fill(o.order_id, D("60000"), D("0.2"), True, 2)
    assert (w.balance("USDT"), w.balance("BTC"), o.executed_qty, o.status) == before
    assert acct.fills() == []
    assert acct.drain_events() == []
    acct.apply_fill(o.order_id, D("60000"), D("0.06"), True, 3)
    with pytest.raises(DomainError):
        acct.apply_fill(o.order_id, D("60000"), D("0.05"), True, 4)  # only 0.04 left
    assert o.executed_qty == D("0.06")


def test_ac5_cancel_and_expire_unlock_and_closed_order_rejected():
    acct, w = _acct({"USDT": "10000"})
    o = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    acct.cancel(o.order_id, 2)
    assert w.balance("USDT") == Balance("USDT", D("10000"), D("0"))
    with pytest.raises(DomainError) as exc:
        acct.cancel(o.order_id, 3)
    assert exc.value.info.code == "order_not_open"
    assert exc.value.info.binance_code == -2011
    o2 = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 4)
    acct.expire(o2.order_id, 5)
    assert o2.status is OrderStatus.EXPIRED
    assert w.balance("USDT") == Balance("USDT", D("10000"), D("0"))
    with pytest.raises(DomainError):
        acct.expire(o2.order_id, 6)


def test_ac8_event_order_new_partial_fill_fill_cancel_expire():
    acct, _ = _acct({"USDT": "10000"})
    o = acct.place(_limit(Side.BUY, "0.1", "60000"), D("60000"), 1)
    acct.apply_fill(o.order_id, D("60000"), D("0.04"), True, 2)
    acct.apply_fill(o.order_id, D("60000"), D("0.06"), True, 3)
    types = [e.type for e in acct.drain_events()]
    assert types[0] is EventType.ORDER_NEW
    assert EventType.ORDER_PARTIALLY_FILLED in types
    assert types.index(EventType.ORDER_PARTIALLY_FILLED) < len(types) - 1
    assert types[-1] is EventType.BALANCE
    assert types.count(EventType.TRADE) == 2
    assert types.index(EventType.ORDER_FILLED) > types.index(EventType.ORDER_PARTIALLY_FILLED)
    o2 = acct.place(_limit(Side.BUY, "0.01", "60000"), D("60000"), 4)
    acct.drain_events()
    acct.cancel(o2.order_id, 5)
    cancel_types = [e.type for e in acct.drain_events()]
    assert EventType.ORDER_CANCELED in cancel_types
    o3 = acct.place(_limit(Side.BUY, "0.01", "60000"), D("60000"), 6)
    acct.drain_events()
    acct.expire(o3.order_id, 7)
    assert EventType.ORDER_EXPIRED in [e.type for e in acct.drain_events()]


# ---------------------------------------------------------------- AC7 seeded invariant


def test_ac7_seeded_invariant_200_ops_btcusdt_and_ethbtc():
    rng = random.Random(20261207)
    acct, w = _acct({"USDT": "50000", "BTC": "5", "ETH": "100"})
    assets = ["USDT", "BTC", "ETH"]
    now = 0
    rejected = 0
    for _ in range(200):
        now += 1
        roll = rng.random()
        open_ = acct.open_orders()
        if roll < 0.6 or not open_:
            sym = rng.choice(["BTCUSDT", "ETHBTC"])
            side = rng.choice([Side.BUY, Side.SELL])
            kind = rng.choice(["LIMIT", "LIMIT_MAKER", "MARKET"])
            if sym == "BTCUSDT":
                ref = D(rng.randint(5_900_000, 6_100_000)) / D(100)
                qty = D(rng.randint(1, 500)) * D("0.00001")
                px = ref
            else:
                ref = D("0.05")
                px = D(rng.randint(4_900, 5_100)) * D("0.00001")
                qty = D(rng.randint(1, 500)) * D("0.0001")
            try:
                if kind == "MARKET":
                    req = OrderRequest(sym, side, OrderType.MARKET, quantity=qty)
                else:
                    req = OrderRequest(
                        sym,
                        side,
                        OrderType[kind],
                        quantity=qty,
                        price=px,
                        time_in_force=GTC if kind == "LIMIT" else None,
                    )
                acct.place(req, ref, now)
            except DomainError:
                rejected += 1
        elif roll < 0.85:
            o = rng.choice(open_)
            left = o.orig_qty - o.executed_qty
            step = D("0.00001") if o.symbol == "BTCUSDT" else D("0.0001")
            steps = int(left / step)
            if steps < 1:
                continue
            take = D(rng.randint(1, steps)) * step
            fill_px = (
                o.price
                if o.price is not None
                else (D("60000") if o.symbol == "BTCUSDT" else D("0.05"))
            )
            acct.apply_fill(o.order_id, fill_px, take, rng.random() < 0.5, now)
        elif roll < 0.95:
            acct.cancel(rng.choice(open_).order_id, now)
        else:
            plain = [o for o in open_ if o.order_list_id == -1]
            if plain:
                acct.expire(rng.choice(plain).order_id, now)
        _invariant(acct, w, assets)
    assert rejected >= 0
    # every open order with a plain limit/limit-maker lock must match an independent calculation
    if all(o.type in (OrderType.LIMIT, OrderType.LIMIT_MAKER) for o in acct.open_orders()):
        expected = _limit_only_locks(acct)
        for asset in assets:
            assert w.balance(asset).locked == expected.get(asset, D("0")), asset
    for asset in assets:
        b = w.balance(asset)
        assert b.free >= 0 and b.locked >= 0


# ---------------------------------------------------------------- OCO full-fill diagnostics


def test_probe6_sell_oco_full_fill_with_spare_btc_succeeds():
    # Same as the failing full-fill test but with 0.2 BTC, so the temporary re-lock fits.
    acct, w = _acct({"BTC": "0.2"})
    up, lo = _sell_oco(acct)
    acct.apply_fill(up.order_id, D("70000"), D("0.1"), True, 2)
    assert up.status is OrderStatus.FILLED
    assert lo.status is OrderStatus.EXPIRED
    assert w.balance("BTC") == Balance("BTC", D("0.1"), D("0"))


def test_probe6_failed_full_fill_must_not_half_apply():
    # BUG-1 fix: a full fill with exactly the locked 0.1 BTC now succeeds (it used to raise
    # halfway through). The fill must be complete and consistent, with no half-applied state.
    acct, w = _acct({"BTC": "0.1"})
    up, lo = _sell_oco(acct)
    acct.apply_fill(up.order_id, D("70000"), D("0.1"), True, 2)
    assert up.executed_qty == D("0.1")
    assert up.status is OrderStatus.FILLED
    assert lo.status is OrderStatus.EXPIRED
    assert w.balance("BTC").locked == D("0")
    assert len(acct.fills()) == 1
