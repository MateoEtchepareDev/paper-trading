import ast
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.rules import (
    qty_for_percent,
    qty_for_quote,
    round_price,
    round_qty,
    validate_order,
    would_take,
)
from papertrading.domain.exchange.symbols import LotSizeFilter, NotionalFilter, SymbolInfo
from papertrading.domain.models import OrderRequest, OrderType, Side, TimeInForce

from .fixtures import BNBUSDT, BTCUSDT, ETHBTC

EXCHANGE_DIR = Path(__file__).resolve().parents[2] / "src" / "papertrading" / "domain" / "exchange"


def _limit(
    price: str,
    qty: str,
    symbol: str = "BTCUSDT",
    side: Side = Side.BUY,
    order_type: OrderType = OrderType.LIMIT,
) -> OrderRequest:
    tif = TimeInForce.GTC if order_type is OrderType.LIMIT else None
    return OrderRequest(
        symbol=symbol,
        side=side,
        type=order_type,
        quantity=Decimal(qty),
        price=Decimal(price),
        time_in_force=tif,
    )


def _market(qty: str | None = None, quote: str | None = None) -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.MARKET,
        quantity=None if qty is None else Decimal(qty),
        quote_order_qty=None if quote is None else Decimal(quote),
    )


def _stop(stop: str, qty: str, order_type: OrderType = OrderType.STOP_LOSS_LIMIT) -> OrderRequest:
    if order_type is OrderType.STOP_LOSS_LIMIT:
        return OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=order_type,
            quantity=Decimal(qty),
            price=Decimal("64000"),
            stop_price=Decimal(stop),
            time_in_force=TimeInForce.GTC,
        )
    return OrderRequest(
        symbol="BTCUSDT",
        side=Side.SELL,
        type=OrderType.STOP_LOSS,
        quantity=Decimal(qty),
        stop_price=Decimal(stop),
    )


# ---- AC2: validate_order rejects bad orders with code, Binance code and hint ----


VALID_ORDERS = [
    pytest.param(_limit("64000", "0.001"), BTCUSDT, Decimal("64000"), id="btc-limit"),
    pytest.param(
        _limit("64000", "0.001", order_type=OrderType.LIMIT_MAKER),
        BTCUSDT,
        Decimal("64000"),
        id="btc-limit-maker",
    ),
    pytest.param(_market(qty="0.001"), BTCUSDT, Decimal("64000"), id="btc-market-quantity"),
    pytest.param(_market(quote="10"), BTCUSDT, Decimal("64000"), id="btc-market-quote"),
    pytest.param(_stop("63000", "0.001"), BTCUSDT, Decimal("64000"), id="btc-stop-loss-limit"),
    pytest.param(
        _stop("63000", "0.001", OrderType.STOP_LOSS),
        BTCUSDT,
        Decimal("64000"),
        id="btc-stop-loss",
    ),
    pytest.param(
        _limit("50000", "0.0001"), BTCUSDT, Decimal("50000"), id="btc-limit-notional-exactly-5"
    ),
    pytest.param(_limit("0.02", "0.1", symbol="ETHBTC"), ETHBTC, Decimal("0.02"), id="eth-limit"),
    pytest.param(
        _limit("600.1", "0.01", symbol="BNBUSDT"), BNBUSDT, Decimal("600"), id="bnb-limit"
    ),
]


@pytest.mark.parametrize(("req", "info", "ref"), VALID_ORDERS)
def test_ac2_valid_orders_pass(req: OrderRequest, info: SymbolInfo, ref: Decimal) -> None:
    validate_order(req, info, ref)


def _expect(
    req: OrderRequest,
    info: SymbolInfo,
    ref: Decimal,
    code: ErrorCode,
    binance_code: int,
    message: str,
    *hint_parts: str,
) -> None:
    with pytest.raises(DomainError) as exc:
        validate_order(req, info, ref)
    assert exc.value.info.code == code
    assert exc.value.info.binance_code == binance_code
    assert str(exc.value) == message
    hint = exc.value.info.hint or ""
    for part in hint_parts:
        assert part in hint


PRICE_MSG = "Filter failure: PRICE_FILTER"
LOT_MSG = "Filter failure: LOT_SIZE"
NOTIONAL_MSG = "Filter failure: NOTIONAL"


def test_ac2_price_off_tick_rejected() -> None:
    _expect(
        _limit("64123.455", "0.001"),
        BTCUSDT,
        Decimal("64000"),
        ErrorCode.FILTER_PRICE,
        -1013,
        PRICE_MSG,
        "64123.45",
        "64123.46",
    )


def test_ac2_stop_price_off_tick_rejected() -> None:
    _expect(
        _stop("63000.005", "0.001"),
        BTCUSDT,
        Decimal("64000"),
        ErrorCode.FILTER_PRICE,
        -1013,
        PRICE_MSG,
        "63000 (down)",
        "63000.01",
    )


@pytest.mark.parametrize(
    ("price", "hint"),
    [("0.001", "at least 0.01"), ("1000001", "at most 1000000")],
    ids=["below-min", "above-max"],
)
def test_ac2_price_out_of_range_rejected(price: str, hint: str) -> None:
    _expect(
        _limit(price, "0.00001"),
        BTCUSDT,
        Decimal("64000"),
        ErrorCode.FILTER_PRICE,
        -1013,
        PRICE_MSG,
        hint,
    )


def test_ac2_quantity_off_step_rejected() -> None:
    _expect(
        _market(qty="0.000015"),
        BTCUSDT,
        Decimal("64000"),
        ErrorCode.FILTER_LOT_SIZE,
        -1013,
        LOT_MSG,
        "0.00001",
        "0.00002",
    )


def test_ac2_quantity_below_minimum_rejected() -> None:
    _expect(
        _market(qty="0.000005"),
        BTCUSDT,
        Decimal("64000"),
        ErrorCode.FILTER_LOT_SIZE,
        -1013,
        LOT_MSG,
        "at least 0.00001",
    )


def test_ac2_quantity_above_maximum_rejected() -> None:
    _expect(
        _market(qty="9001"),
        BTCUSDT,
        Decimal("64000"),
        ErrorCode.FILTER_LOT_SIZE,
        -1013,
        LOT_MSG,
        "at most 9000",
    )


def test_ac2_market_lot_size_used_when_step_set() -> None:
    info = replace(
        BTCUSDT,
        market_lot_size=LotSizeFilter(
            min_qty=Decimal("0.001"), max_qty=Decimal("100"), step_size=Decimal("0.001")
        ),
    )
    _expect(
        _market(qty="0.0015"),
        info,
        Decimal("64000"),
        ErrorCode.FILTER_MARKET_LOT_SIZE,
        -1013,
        "Filter failure: MARKET_LOT_SIZE",
        "0.001",
        "0.002",
    )


@pytest.mark.parametrize(
    "order",
    [
        pytest.param(_limit("60000", "0.00005"), id="limit"),
        pytest.param(_market(qty="0.00005"), id="market-quantity"),
        pytest.param(_market(quote="4"), id="market-quote"),
    ],
)
def test_ac2_notional_below_five_rejected(order: OrderRequest) -> None:
    _expect(
        order,
        BTCUSDT,
        Decimal("60000"),
        ErrorCode.FILTER_MIN_NOTIONAL,
        -1013,
        NOTIONAL_MSG,
        "5 USDT",
    )


def test_ac2_notional_hint_gives_nearest_valid_quantity() -> None:
    _expect(
        _limit("60000", "0.00005"),
        BTCUSDT,
        Decimal("60000"),
        ErrorCode.FILTER_MIN_NOTIONAL,
        -1013,
        NOTIONAL_MSG,
        "increase quantity to at least 0.00009",
    )


def test_ac2_market_notional_not_checked_when_not_applied() -> None:
    info = replace(
        BTCUSDT,
        notional=NotionalFilter(
            min_notional=Decimal("5"),
            apply_min_to_market=False,
            max_notional=Decimal("9000000"),
            apply_max_to_market=False,
            avg_price_mins=5,
        ),
    )
    validate_order(_market(qty="0.00005"), info, Decimal("60000"))


def test_ac2_market_max_notional_not_checked_when_not_applied() -> None:
    validate_order(_market(qty="9000"), BTCUSDT, Decimal("1000000"))


def test_ac2_limit_notional_above_maximum_rejected() -> None:
    _expect(
        _limit("1000000", "10"),
        BTCUSDT,
        Decimal("1000000"),
        ErrorCode.FILTER_NOTIONAL,
        -1013,
        NOTIONAL_MSG,
        "at most 9000000 USDT",
    )


def test_ac2_unknown_symbol_rejected() -> None:
    _expect(
        _limit("64000", "0.001", symbol="ETHUSDT"),
        BTCUSDT,
        Decimal("64000"),
        ErrorCode.UNKNOWN_SYMBOL,
        -1121,
        "Invalid symbol.",
    )


def test_ac2_symbol_not_trading_rejected() -> None:
    halted = replace(BTCUSDT, status="BREAK")
    with pytest.raises(DomainError) as exc:
        validate_order(_limit("64000", "0.001"), halted, Decimal("64000"))
    assert exc.value.info.code == ErrorCode.SYMBOL_NOT_TRADING
    assert "BREAK" in (exc.value.info.hint or "")


def test_ac2_disallowed_order_type_rejected() -> None:
    info = replace(BTCUSDT, order_types=frozenset({OrderType.MARKET, OrderType.LIMIT}))
    _expect(
        _stop("63000", "0.001", OrderType.STOP_LOSS),
        info,
        Decimal("64000"),
        ErrorCode.ORDER_TYPE_NOT_ALLOWED,
        -1014,
        "Unsupported order combination",
        "STOP_LOSS",
    )


# ---- would_take (LIMIT_MAKER crosses the book) ----


@pytest.mark.parametrize(
    ("req", "bid", "ask", "expected"),
    [
        pytest.param(
            _limit("64000", "0.001", order_type=OrderType.LIMIT_MAKER),
            "63999",
            "64000",
            True,
            id="buy-at-ask",
        ),
        pytest.param(
            _limit("63999", "0.001", order_type=OrderType.LIMIT_MAKER),
            "63998",
            "64000",
            False,
            id="buy-below-ask",
        ),
        pytest.param(
            _limit("64000", "0.001", order_type=OrderType.LIMIT_MAKER, side=Side.SELL),
            "64000",
            "64001",
            True,
            id="sell-at-bid",
        ),
        pytest.param(
            _limit("64001", "0.001", order_type=OrderType.LIMIT_MAKER, side=Side.SELL),
            "64000",
            "64001",
            False,
            id="sell-above-bid",
        ),
        pytest.param(
            _limit("70000", "0.001"), "63999", "64000", False, id="plain-limit-never-checked"
        ),
    ],
)
def test_ac2_would_take_for_limit_maker(
    req: OrderRequest, bid: str, ask: str, expected: bool
) -> None:
    assert would_take(req, Decimal(bid), Decimal(ask)) is expected


# ---- AC3: rounding and sizing helpers ----


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("64123.459", "64123.45"),
        ("64123.45", "64123.45"),
        ("64123.4499", "64123.44"),
        ("0.0199", "0.01"),
    ],
)
def test_ac3_round_price_btcusdt_down_to_tick(value: str, expected: str) -> None:
    assert round_price(Decimal(value), BTCUSDT.price_filter) == Decimal(expected)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0.0234599", "0.02345"), ("0.02345", "0.02345"), ("0.0000199", "0.00001")],
)
def test_ac3_round_price_ethbtc_down_to_tick(value: str, expected: str) -> None:
    assert round_price(Decimal(value), ETHBTC.price_filter) == Decimal(expected)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1.23456789", "1.23456"),
        ("0.0000199998", "0.00001"),
        ("0.00002", "0.00002"),
        ("0.00001", "0.00001"),
    ],
)
def test_ac3_round_qty_btcusdt_down_to_step(value: str, expected: str) -> None:
    assert round_qty(Decimal(value), BTCUSDT.lot_size) == Decimal(expected)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0.0999995", "0.0999"), ("1.23459", "1.2345"), ("0.1", "0.1")],
)
def test_ac3_round_qty_ethbtc_down_to_step(value: str, expected: str) -> None:
    assert round_qty(Decimal(value), ETHBTC.lot_size) == Decimal(expected)


@pytest.mark.parametrize(
    ("quote", "price", "expected"),
    [
        ("100", "50000", "0.002"),
        ("99.99999", "50000", "0.00199"),
        ("100", "64000", "0.00156"),
    ],
    ids=["exact", "just-below-step", "rounds-down"],
)
def test_ac3_qty_for_quote_btcusdt(quote: str, price: str, expected: str) -> None:
    assert qty_for_quote(Decimal(quote), Decimal(price), BTCUSDT) == Decimal(expected)


@pytest.mark.parametrize(
    ("quote", "price", "expected"),
    [("0.001", "0.02", "0.05"), ("0.00199999", "0.02", "0.0999")],
    ids=["exact", "just-below-step"],
)
def test_ac3_qty_for_quote_ethbtc(quote: str, price: str, expected: str) -> None:
    assert qty_for_quote(Decimal(quote), Decimal(price), ETHBTC) == Decimal(expected)


def test_ac3_qty_for_quote_rounds_to_zero_rejected() -> None:
    with pytest.raises(DomainError) as exc:
        qty_for_quote(Decimal("0.5"), Decimal("60000"), BTCUSDT)
    assert exc.value.info.code == ErrorCode.FILTER_LOT_SIZE
    assert "rounds down to 0" in (exc.value.info.hint or "")


def test_ac3_qty_for_quote_below_notional_rejected() -> None:
    with pytest.raises(DomainError) as exc:
        qty_for_quote(Decimal("4"), Decimal("64000"), BTCUSDT)
    assert exc.value.info.code == ErrorCode.FILTER_MIN_NOTIONAL
    assert "increase quantity to at least 0.00008" in (exc.value.info.hint or "")


@pytest.mark.parametrize(
    ("pct", "free", "side", "price", "info", "expected"),
    [
        ("50", "1000", Side.BUY, "50000", BTCUSDT, "0.01"),
        ("100", "1000", Side.BUY, "64000", BTCUSDT, "0.01562"),
        ("50", "0.12345", Side.SELL, "50000", BTCUSDT, "0.06172"),
        ("25", "2", Side.SELL, "0.02", ETHBTC, "0.5"),
        ("10", "1000", Side.BUY, "600", BNBUSDT, "0.166"),
    ],
    ids=["btc-buy-50", "btc-buy-100-rounds", "btc-sell-50", "eth-sell-25", "bnb-buy-10"],
)
def test_ac3_qty_for_percent(
    pct: str, free: str, side: Side, price: str, info: SymbolInfo, expected: str
) -> None:
    result = qty_for_percent(Decimal(pct), Decimal(free), side, Decimal(price), info)
    assert result == Decimal(expected)


def test_ac3_qty_for_percent_sell_below_notional_rejected() -> None:
    with pytest.raises(DomainError) as exc:
        qty_for_percent(Decimal("100"), Decimal("0.00001"), Side.SELL, Decimal("64000"), BTCUSDT)
    assert exc.value.info.code == ErrorCode.FILTER_MIN_NOTIONAL


def test_ac3_qty_for_percent_zero_rejected() -> None:
    with pytest.raises(DomainError) as exc:
        qty_for_percent(Decimal("0"), Decimal("1"), Side.SELL, Decimal("64000"), BTCUSDT)
    assert exc.value.info.code == ErrorCode.FILTER_LOT_SIZE


@pytest.mark.parametrize("pct", ["101", "-1"], ids=["above-100", "negative"])
def test_ac3_qty_for_percent_out_of_range_rejected(pct: str) -> None:
    with pytest.raises(DomainError) as exc:
        qty_for_percent(Decimal(pct), Decimal("1000"), Side.BUY, Decimal("64000"), BTCUSDT)
    assert exc.value.info.location == "pct"


# ---- AC5: no float arithmetic in rules.py and fees.py ----


@pytest.mark.parametrize("module", ["rules.py", "fees.py"])
def test_ac5_no_float_in_rules_and_fees(module: str) -> None:
    tree = ast.parse((EXCHANGE_DIR / module).read_text(encoding="utf-8"))
    float_literals = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, float)
    ]
    float_calls = [
        node.lineno for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "float"
    ]
    assert float_literals == []
    assert float_calls == []
