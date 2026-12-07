"""F15 domain: open-order limits (AC3), SELL quoteOrderQty lock (AC2), saving and restoring the
account exactly, and average cost and realised P&L."""

from decimal import Decimal

import pytest
from application.paper_support import SYMBOLS, ZERO_FEES

from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.positions import build_positions, realized_by_quote
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import OrderRequest, OrderStatus, OrderType, Side, TimeInForce

D = Decimal


def account(balances: dict[str, str], fees: FeeSchedule = ZERO_FEES) -> tuple[Account, Wallet]:
    wallet = Wallet({k: D(v) for k, v in balances.items()})
    return Account(wallet, SYMBOLS, fees, owner_id="test"), wallet


def limit_buy(qty: str = "0.1", price: str = "100") -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT,
        quantity=D(qty),
        price=D(price),
        time_in_force=TimeInForce.GTC,
    )


def stop_sell(stop: str = "90") -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=Side.SELL,
        type=OrderType.STOP_LOSS,
        quantity=D("0.1"),
        stop_price=D(stop),
    )


def market(side: Side, qty: str) -> OrderRequest:
    return OrderRequest(symbol="BTCUSDT", side=side, type=OrderType.MARKET, quantity=D(qty))


def fill_market(acct: Account, side: Side, qty: str, price: str, now: int) -> None:
    order = acct.place(market(side, qty), D(price), now)
    acct.apply_fill(order.order_id, D(price), D(qty), False, now)


def test_the_201st_open_order_on_a_symbol_is_rejected_with_binance_text() -> None:
    acct, _ = account({"USDT": "100000"})
    for now in range(200):
        acct.place(limit_buy(), D("100"), now)
    with pytest.raises(DomainError) as caught:
        acct.place(limit_buy(), D("100"), 500)
    assert caught.value.info.message == "Filter failure: MAX_NUM_ORDERS"
    assert caught.value.info.binance_code == -2010
    assert len(acct.open_orders("BTCUSDT")) == 200


def test_the_6th_open_stop_on_a_symbol_is_rejected_with_binance_text() -> None:
    acct, _ = account({"BTC": "10"})
    for now in range(5):
        acct.place(stop_sell(), D("100"), now)
    with pytest.raises(DomainError) as caught:
        acct.place(stop_sell(), D("100"), 10)
    assert caught.value.info.message == "Filter failure: MAX_NUM_ALGO_ORDERS"
    assert caught.value.info.binance_code == -2010


def test_a_sell_by_quote_locks_base_and_keeps_the_rest_free() -> None:
    acct, wallet = account({"BTC": "2"})
    order = OrderRequest(
        symbol="BTCUSDT", side=Side.SELL, type=OrderType.MARKET, quote_order_qty=D("150")
    )
    placed = acct.place(order, D("100"), 1)
    assert placed.status is OrderStatus.NEW
    assert acct.lock_of(placed.order_id) == ("BTC", D("1.5") * D("1.05"))
    assert wallet.balance("BTC").free == D("2") - D("1.5") * D("1.05")


def test_saving_and_restoring_the_account_gives_the_same_orders_fills_and_locks() -> None:
    acct, wallet = account({"USDT": "10000"})
    acct.place(limit_buy("0.5", "100"), D("100"), 1)
    acct.apply_fill(1, D("99"), D("0.2"), True, 2)
    state = acct.state()

    wallet2 = Wallet()
    wallet2.restore(
        {b.asset: b.free for b in wallet.balances()},
        {b.asset: b.locked for b in wallet.balances()},
    )
    restored = Account(wallet2, SYMBOLS, ZERO_FEES, owner_id="test")
    restored.restore(state)

    assert restored.open_orders() == acct.open_orders()
    assert restored.fills() == acct.fills()
    assert restored.locked_by_asset() == acct.locked_by_asset()
    assert restored.state() == acct.state()


def test_a_restored_open_order_releases_its_lock_when_cancelled() -> None:
    acct, wallet = account({"USDT": "10000"})
    acct.place(limit_buy("0.5", "100"), D("100"), 1)
    state = acct.state()
    wallet2 = Wallet()
    wallet2.restore(
        {b.asset: b.free for b in wallet.balances()},
        {b.asset: b.locked for b in wallet.balances()},
    )
    fresh = Account(wallet2, SYMBOLS, ZERO_FEES, owner_id="test")
    fresh.restore(state)
    fresh.cancel(1, 3)
    assert wallet2.balance("USDT").locked == D("0")
    assert wallet2.balance("USDT").free == D("10000")


def test_average_cost_and_realised_pnl_follow_the_fills() -> None:
    acct, _ = account({"USDT": "10000"})
    fill_market(acct, Side.BUY, "1", "100", 1)
    fill_market(acct, Side.BUY, "1", "100", 2)
    fill_market(acct, Side.SELL, "0.5", "110", 3)
    btc = build_positions(acct.fills(), SYMBOLS)["BTC"]
    assert btc.qty == D("1.5")
    assert btc.avg_cost == D("100")
    assert btc.realized == D("5")
    assert realized_by_quote(acct.fills(), SYMBOLS) == {"USDT": D("5")}


def test_a_closed_holding_resets_the_average_cost() -> None:
    acct, _ = account({"USDT": "10000"})
    fill_market(acct, Side.BUY, "1", "100", 1)
    fill_market(acct, Side.SELL, "1", "120", 2)
    btc = build_positions(acct.fills(), SYMBOLS)["BTC"]
    assert btc.qty == D("0")
    assert btc.avg_cost == D("0")
    assert btc.realized == D("20")


def test_a_fee_in_the_quote_asset_is_taken_from_the_proceeds() -> None:
    fees = FeeSchedule(maker=D("0.001"), taker=D("0.001"))
    acct, _ = account({"USDT": "10000", "BTC": "10"}, fees)
    fill_market(acct, Side.SELL, "1", "100", 1)
    fill = acct.fills()[0]
    assert fill.commission_asset == "USDT"
    assert fill.commission == D("0.1")
