"""Tester-written extra checks for F03 (boundaries and edge cases the builder tests skip)."""

from dataclasses import replace
from decimal import Decimal

import pytest

from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.fees import FeeSchedule, commission
from papertrading.domain.exchange.rules import (
    qty_for_percent,
    round_qty,
    validate_order,
)
from papertrading.domain.models import OrderRequest, OrderType, Side, TimeInForce

from .fixtures import BTCUSDT, ETHBTC

D = Decimal


def _limit(qty: str, price: str) -> OrderRequest:
    return OrderRequest(
        "BTCUSDT",
        Side.BUY,
        OrderType.LIMIT,
        quantity=D(qty),
        price=D(price),
        time_in_force=TimeInForce.GTC,
    )


def test_limit_notional_exactly_five_passes() -> None:
    # 0.0001 * 50000 == 5 exactly, and 0.0001 is on the 0.00001 step
    validate_order(_limit("0.0001", "50000"), BTCUSDT, D("50000"))


def test_limit_notional_just_below_five_rejected() -> None:
    with pytest.raises(DomainError) as exc:
        validate_order(_limit("0.0001", "49999"), BTCUSDT, D("49999"))
    assert exc.value.info.code == ErrorCode.FILTER_MIN_NOTIONAL
    assert exc.value.info.binance_code == -1013


def test_market_quote_order_qty_boundary() -> None:
    ok = OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("5"))
    validate_order(ok, BTCUSDT, D("40000"))
    low = OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quote_order_qty=D("4.99"))
    with pytest.raises(DomainError) as exc:
        validate_order(low, BTCUSDT, D("40000"))
    assert exc.value.info.code == ErrorCode.FILTER_MIN_NOTIONAL


def test_stop_loss_market_min_notional_applies_with_ref_price() -> None:
    req = OrderRequest(
        "BTCUSDT", Side.SELL, OrderType.STOP_LOSS, quantity=D("0.0001"), stop_price=D("40000")
    )
    with pytest.raises(DomainError) as exc:
        validate_order(req, BTCUSDT, D("40000"))
    assert exc.value.info.code == ErrorCode.FILTER_MIN_NOTIONAL


def test_stop_loss_limit_notional_uses_limit_price_not_ref() -> None:
    # limit price 40000 gives 4 USDT, ref price 1000000 would pass: must reject
    req = OrderRequest(
        "BTCUSDT",
        Side.SELL,
        OrderType.STOP_LOSS_LIMIT,
        quantity=D("0.0001"),
        price=D("40000"),
        stop_price=D("39000"),
        time_in_force=TimeInForce.GTC,
    )
    with pytest.raises(DomainError) as exc:
        validate_order(req, BTCUSDT, D("1000000"))
    assert exc.value.info.code == ErrorCode.FILTER_MIN_NOTIONAL


def test_price_and_stop_price_both_checked_for_tick() -> None:
    req = OrderRequest(
        "BTCUSDT",
        Side.SELL,
        OrderType.STOP_LOSS_LIMIT,
        quantity=D("0.001"),
        price=D("64123.45"),
        stop_price=D("64123.455"),
        time_in_force=TimeInForce.GTC,
    )
    with pytest.raises(DomainError) as exc:
        validate_order(req, BTCUSDT, D("64000"))
    assert exc.value.info.location == "stop_price"


def test_round_qty_just_below_step_eth() -> None:
    assert round_qty(D("0.00099999"), ETHBTC.lot_size) == D("0.0009")


def test_qty_for_percent_full_sell_exact() -> None:
    assert qty_for_percent(D("100"), D("0.12345"), Side.SELL, D("64000"), BTCUSDT) == D("0.12345")


def test_bnb_fee_exactly_equal_to_balance_uses_bnb() -> None:
    fees = FeeSchedule(use_bnb=True)
    amount, asset = commission(
        Side.SELL,
        D("64000"),
        D("0.5"),
        True,
        BTCUSDT,
        fees,
        bnb_free=D("0.04"),
        bnb_quote_price=D("600"),
    )
    assert (amount, asset) == (D("0.04000000"), "BNB")


def test_bnb_one_satoshi_short_falls_back() -> None:
    fees = FeeSchedule(use_bnb=True)
    amount, asset = commission(
        Side.SELL,
        D("64000"),
        D("0.5"),
        True,
        BTCUSDT,
        fees,
        bnb_free=D("0.03999999"),
        bnb_quote_price=D("600"),
    )
    assert (amount, asset) == (D("32.00000000"), "USDT")


def test_bnb_zero_price_falls_back() -> None:
    fees = FeeSchedule(use_bnb=True)
    amount, asset = commission(
        Side.BUY,
        D("64000"),
        D("0.5"),
        False,
        BTCUSDT,
        fees,
        bnb_free=D("10"),
        bnb_quote_price=D("0"),
    )
    assert (amount, asset) == (D("0.00050000"), "BTC")


def test_trailing_delta_boundaries_accepted() -> None:
    for delta in (10, 2000):
        OrderRequest(
            "BTCUSDT", Side.BUY, OrderType.STOP_LOSS, quantity=D("1"), trailing_delta=delta
        )


def test_market_with_both_quantity_and_quote_rejected_with_binance_code() -> None:
    with pytest.raises(DomainError) as exc:
        OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quantity=D("1"), quote_order_qty=D("5"))
    assert exc.value.info.binance_code == -1106
    assert str(exc.value) == "Parameter 'quote_order_qty' sent when not required."


def test_replace_keeps_domain_shape_checks() -> None:
    # dataclasses.replace re-runs __post_init__, so a bad edit is still caught
    good = OrderRequest("BTCUSDT", Side.BUY, OrderType.MARKET, quantity=D("1"))
    with pytest.raises(DomainError):
        replace(good, price=D("1"))
