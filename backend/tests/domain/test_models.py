from collections.abc import Callable
from decimal import Decimal

import pytest

from papertrading.domain.errors import (
    DomainError,
    ErrorCode,
    ErrorInfo,
    insufficient_balance_error,
    order_type_not_allowed_error,
    unknown_symbol_error,
    would_take_error,
)
from papertrading.domain.models import (
    Balance,
    OrderRequest,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

QTY = Decimal("0.001")
PRICE = Decimal("64000")
STOP = Decimal("63000")
TRAIL = 100


def _market_qty() -> OrderRequest:
    return OrderRequest(symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET, quantity=QTY)


VALID_SHAPES = [
    pytest.param(_market_qty, id="market-quantity"),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET, quote_order_qty=Decimal("10")
        ),
        id="market-quote-order-qty",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
        ),
        id="limit",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.SELL, type=OrderType.LIMIT_MAKER, quantity=QTY, price=PRICE
        ),
        id="limit-maker",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS,
            quantity=QTY,
            stop_price=STOP,
        ),
        id="stop-loss-stop-price",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS,
            quantity=QTY,
            trailing_delta=TRAIL,
        ),
        id="stop-loss-trailing",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.TAKE_PROFIT,
            quantity=QTY,
            stop_price=STOP,
        ),
        id="take-profit",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS_LIMIT,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
            stop_price=STOP,
        ),
        id="stop-loss-limit",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.TAKE_PROFIT_LIMIT,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.IOC,
            trailing_delta=TRAIL,
        ),
        id="take-profit-limit-trailing",
    ),
]

# (factory, field named in the error, Binance code)
MISSING_FIELD = [
    pytest.param(
        lambda: OrderRequest(symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET),
        "quantity",
        -1102,
        id="market-no-quantity-or-quote",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
        ),
        "quantity",
        -1102,
        id="limit-no-quantity",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=QTY,
            time_in_force=TimeInForce.GTC,
        ),
        "price",
        -1102,
        id="limit-no-price",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.BUY, type=OrderType.LIMIT, quantity=QTY, price=PRICE
        ),
        "time_in_force",
        -1102,
        id="limit-no-time-in-force",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.SELL, type=OrderType.LIMIT_MAKER, quantity=QTY
        ),
        "price",
        -1102,
        id="limit-maker-no-price",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.SELL, type=OrderType.LIMIT_MAKER, price=PRICE
        ),
        "quantity",
        -1102,
        id="limit-maker-no-quantity",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.SELL, type=OrderType.STOP_LOSS, stop_price=STOP
        ),
        "quantity",
        -1102,
        id="stop-loss-no-quantity",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.SELL, type=OrderType.STOP_LOSS, quantity=QTY
        ),
        "stop_price",
        -1102,
        id="stop-loss-no-stop-or-trailing",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.SELL, type=OrderType.TAKE_PROFIT, quantity=QTY
        ),
        "stop_price",
        -1102,
        id="take-profit-no-stop-or-trailing",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS_LIMIT,
            quantity=QTY,
            time_in_force=TimeInForce.GTC,
            stop_price=STOP,
        ),
        "price",
        -1102,
        id="stop-loss-limit-no-price",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS_LIMIT,
            quantity=QTY,
            price=PRICE,
            stop_price=STOP,
        ),
        "time_in_force",
        -1102,
        id="stop-loss-limit-no-time-in-force",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.TAKE_PROFIT_LIMIT,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
        ),
        "stop_price",
        -1102,
        id="take-profit-limit-no-stop-or-trailing",
    ),
]

# (factory, field that must not be sent, Binance code)
NOT_ALLOWED = [
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET, quantity=QTY, price=PRICE
        ),
        "price",
        -1106,
        id="market-with-price",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET, quantity=QTY, stop_price=STOP
        ),
        "stop_price",
        -1106,
        id="market-with-stop-price",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.MARKET,
            quantity=QTY,
            time_in_force=TimeInForce.GTC,
        ),
        "time_in_force",
        -1106,
        id="market-with-time-in-force",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.MARKET,
            quantity=QTY,
            quote_order_qty=Decimal("10"),
        ),
        "quote_order_qty",
        -1106,
        id="market-quantity-and-quote",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
            quote_order_qty=Decimal("10"),
        ),
        "quote_order_qty",
        -1106,
        id="limit-with-quote-order-qty",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
            stop_price=STOP,
        ),
        "stop_price",
        -1106,
        id="limit-with-stop-price",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.LIMIT_MAKER,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
        ),
        "time_in_force",
        -1106,
        id="limit-maker-with-time-in-force",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.LIMIT_MAKER,
            quantity=QTY,
            price=PRICE,
            quote_order_qty=Decimal("10"),
        ),
        "quote_order_qty",
        -1106,
        id="limit-maker-with-quote-order-qty",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT", side=Side.SELL, type=OrderType.STOP_LOSS, quantity=QTY, price=PRICE
        ),
        "price",
        -1106,
        id="stop-loss-with-price",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS,
            quantity=QTY,
            stop_price=STOP,
            time_in_force=TimeInForce.GTC,
        ),
        "time_in_force",
        -1106,
        id="stop-loss-with-time-in-force",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.TAKE_PROFIT,
            quantity=QTY,
            stop_price=STOP,
            quote_order_qty=Decimal("10"),
        ),
        "quote_order_qty",
        -1106,
        id="take-profit-with-quote-order-qty",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS_LIMIT,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
            stop_price=STOP,
            quote_order_qty=Decimal("10"),
        ),
        "quote_order_qty",
        -1106,
        id="stop-loss-limit-with-quote-order-qty",
    ),
    pytest.param(
        lambda: OrderRequest(
            symbol="BTCUSDT",
            side=Side.BUY,
            type=OrderType.LIMIT,
            quantity=QTY,
            price=PRICE,
            time_in_force=TimeInForce.GTC,
            trailing_delta=TRAIL,
        ),
        "trailing_delta",
        -1106,
        id="limit-with-trailing-delta",
    ),
]


@pytest.mark.parametrize("factory", VALID_SHAPES)
def test_ac1_valid_shape_is_accepted(factory: Callable[[], OrderRequest]) -> None:
    assert isinstance(factory(), OrderRequest)


@pytest.mark.parametrize(("factory", "field_name", "binance_code"), MISSING_FIELD)
def test_ac1_missing_required_field_rejected(
    factory: Callable[[], OrderRequest], field_name: str, binance_code: int
) -> None:
    with pytest.raises(DomainError) as exc:
        factory()
    assert exc.value.info.code == ErrorCode.ORDER_SHAPE
    assert exc.value.info.location == field_name
    assert exc.value.info.binance_code == binance_code
    assert exc.value.info.hint is not None


@pytest.mark.parametrize(("factory", "field_name", "binance_code"), NOT_ALLOWED)
def test_ac1_field_not_allowed_for_type_rejected(
    factory: Callable[[], OrderRequest], field_name: str, binance_code: int
) -> None:
    with pytest.raises(DomainError) as exc:
        factory()
    assert exc.value.info.code == ErrorCode.ORDER_SHAPE
    assert exc.value.info.location == field_name
    assert exc.value.info.binance_code == binance_code
    assert "sent when not required" in exc.value.info.message


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(
            lambda: OrderRequest(
                symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET, quantity=Decimal("0")
            ),
            id="quantity-zero",
        ),
        pytest.param(
            lambda: OrderRequest(
                symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET, quantity=Decimal("-1")
            ),
            id="quantity-negative",
        ),
        pytest.param(
            lambda: OrderRequest(
                symbol="BTCUSDT",
                side=Side.BUY,
                type=OrderType.LIMIT,
                quantity=QTY,
                price=Decimal("0"),
                time_in_force=TimeInForce.GTC,
            ),
            id="price-zero",
        ),
        pytest.param(
            lambda: OrderRequest(
                symbol="BTCUSDT",
                side=Side.SELL,
                type=OrderType.STOP_LOSS,
                quantity=QTY,
                stop_price=Decimal("-5"),
            ),
            id="stop-price-negative",
        ),
    ],
)
def test_ac1_quantities_and_prices_must_be_positive(factory: Callable[[], OrderRequest]) -> None:
    with pytest.raises(DomainError) as exc:
        factory()
    assert exc.value.info.binance_code == -1102


@pytest.mark.parametrize(
    ("delta", "accepted"),
    [(9, False), (10, True), (2000, True), (2001, False)],
)
def test_ac1_trailing_delta_range(delta: int, accepted: bool) -> None:
    def build() -> OrderRequest:
        return OrderRequest(
            symbol="BTCUSDT",
            side=Side.SELL,
            type=OrderType.STOP_LOSS,
            quantity=QTY,
            trailing_delta=delta,
        )

    if accepted:
        assert build().trailing_delta == delta
    else:
        with pytest.raises(DomainError) as exc:
            build()
        assert exc.value.info.location == "trailing_delta"


def test_ac6_str_of_domain_error_is_binance_message() -> None:
    with pytest.raises(DomainError) as exc:
        OrderRequest(
            symbol="BTCUSDT", side=Side.BUY, type=OrderType.LIMIT, quantity=QTY, price=PRICE
        )
    assert (
        str(exc.value)
        == "Mandatory parameter 'time_in_force' was not sent, was empty/null, or malformed."
    )
    assert exc.value.info.message == str(exc.value)


@pytest.mark.parametrize(
    ("info", "message", "binance_code"),
    [
        pytest.param(
            unknown_symbol_error("FOOUSDT").info, "Invalid symbol.", -1121, id="unknown-symbol"
        ),
        pytest.param(
            order_type_not_allowed_error("STOP_LOSS", "BTCUSDT", "MARKET").info,
            "Unsupported order combination",
            -1014,
            id="type-not-allowed",
        ),
        pytest.param(
            would_take_error(Decimal("64000"), Decimal("63999")).info,
            "Order would immediately match and take.",
            -2010,
            id="would-take",
        ),
        pytest.param(
            insufficient_balance_error("USDT", Decimal("100"), Decimal("20")).info,
            "Account has insufficient balance for requested action.",
            -2010,
            id="insufficient-balance",
        ),
    ],
)
def test_ac6_catalogue_messages_and_binance_codes(
    info: ErrorInfo, message: str, binance_code: int
) -> None:
    err = DomainError(info)
    assert str(err) == message
    assert err.info.binance_code == binance_code
    assert err.info.hint


def test_ac6_error_info_carries_code_hint_and_details() -> None:
    info = insufficient_balance_error("USDT", Decimal("100"), Decimal("20")).info
    assert info.code == ErrorCode.INSUFFICIENT_BALANCE
    assert info.hint == (
        "needs 100 USDT, free is 20 USDT; reduce the quantity, size by percent "
        "(for example percent=100 uses all that is free, rounded down to the step), "
        "or cancel open orders"
    )
    assert dict(info.details) == {"asset": "USDT"}


def test_ac6_error_info_details_default_is_empty_per_instance() -> None:
    first = ErrorInfo(code="x", message="m")
    second = ErrorInfo(code="x", message="m")
    assert dict(first.details) == {}
    assert first.details is not second.details
    assert first.hint is None and first.binance_code is None


def test_enums_use_binance_values() -> None:
    assert [t.value for t in OrderType] == [
        "MARKET",
        "LIMIT",
        "LIMIT_MAKER",
        "STOP_LOSS",
        "STOP_LOSS_LIMIT",
        "TAKE_PROFIT",
        "TAKE_PROFIT_LIMIT",
        "STOP_MARKET",
        "TAKE_PROFIT_MARKET",
    ]
    assert OrderStatus.PARTIALLY_FILLED == "PARTIALLY_FILLED"
    assert OrderSource.MANUAL == "manual"


def test_balance_total_is_free_plus_locked() -> None:
    balance = Balance(asset="BTC", free=Decimal("0.5"), locked=Decimal("0.25"))
    assert balance.total == Decimal("0.75")


def test_float_amounts_are_rejected_with_shape_error() -> None:
    from papertrading.domain.errors import DomainError, ErrorCode
    from papertrading.domain.models import OrderRequest, OrderType, Side, TimeInForce

    with pytest.raises(DomainError) as err:
        OrderRequest(
            "BTCUSDT",
            Side.BUY,
            OrderType.LIMIT,
            quantity=0.5,  # type: ignore[arg-type]
            price=Decimal("64000"),
            time_in_force=TimeInForce.GTC,
        )
    assert err.value.info.code == ErrorCode.ORDER_SHAPE


def test_trailing_stop_with_activation_price_is_allowed() -> None:
    """Binance spot accepts stopPrice together with trailingDelta (activation price)."""
    req = OrderRequest(
        "BTCUSDT",
        Side.SELL,
        OrderType.STOP_LOSS_LIMIT,
        quantity=Decimal("0.1"),
        price=Decimal("64000"),
        stop_price=Decimal("65000"),
        trailing_delta=100,
        time_in_force=TimeInForce.GTC,
    )
    assert req.stop_price == Decimal("65000")
    assert req.trailing_delta == 100
