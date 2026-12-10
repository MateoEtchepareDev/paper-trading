from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum


class ErrorCode(StrEnum):
    ORDER_SHAPE = "order_shape"
    UNKNOWN_SYMBOL = "unknown_symbol"
    SYMBOL_NOT_TRADING = "symbol_not_trading"
    ORDER_TYPE_NOT_ALLOWED = "order_type_not_allowed"
    ORDER_WOULD_TRIGGER = "order_would_trigger"
    FILTER_PRICE = "filter_price"
    FILTER_LOT_SIZE = "filter_lot_size"
    FILTER_MARKET_LOT_SIZE = "filter_market_lot_size"
    FILTER_NOTIONAL = "filter_notional"
    FILTER_MIN_NOTIONAL = "filter_min_notional"
    FILTER_MAX_NUM_ORDERS = "filter_max_num_orders"
    FILTER_MAX_NUM_ALGO_ORDERS = "filter_max_num_algo_orders"
    ALGO_LIMIT = "algo_limit"
    WOULD_TAKE = "would_take"
    NO_MARKET_DATA = "no_market_data"
    INSUFFICIENT_BALANCE = "insufficient_balance"
    ORDER_NOT_FOUND = "order_not_found"
    ORDER_NOT_OPEN = "order_not_open"
    DUPLICATE_CLIENT_ORDER_ID = "duplicate_client_order_id"
    RESERVATION_EXISTS = "reservation_exists"
    RESERVATION_NOT_FOUND = "reservation_not_found"
    RESERVATION_HAS_LOCKED_FUNDS = "reservation_has_locked_funds"
    LOCKED_FUNDS = "locked_funds"


@dataclass(frozen=True, slots=True)
class ErrorInfo:
    code: str
    message: str
    hint: str | None = None
    location: str | None = None
    binance_code: int | None = None
    details: Mapping[str, str] = field(default_factory=dict[str, str])


class DomainError(Exception):
    def __init__(self, info: ErrorInfo) -> None:
        super().__init__(info.message)
        self.info = info


BINANCE_MALFORMED = -1102
BINANCE_NOT_REQUIRED = -1106
BINANCE_FILTER = -1013
BINANCE_UNKNOWN_SYMBOL = -1121
BINANCE_TYPE_NOT_ALLOWED = -1014
BINANCE_WOULD_MATCH = -2010
BINANCE_WOULD_TRIGGER = -2021
BINANCE_DUPLICATE = -2010
BINANCE_UNKNOWN_ORDER = -2011
BINANCE_NO_SUCH_ORDER = -2013
BINANCE_MAX_ORDERS = -2010


def fmt_decimal(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def shape_error(name: str, hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.ORDER_SHAPE,
            message=f"Mandatory parameter '{name}' was not sent, was empty/null, or malformed.",
            hint=hint,
            location=name,
            binance_code=BINANCE_MALFORMED,
        )
    )


def would_trigger_error(hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.ORDER_WOULD_TRIGGER,
            message="Order would immediately trigger.",
            hint=hint,
            location="activationPrice",
            binance_code=BINANCE_WOULD_TRIGGER,
        )
    )


def not_required_error(name: str, hint: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.ORDER_SHAPE,
            message=f"Parameter '{name}' sent when not required.",
            hint=hint,
            location=name,
            binance_code=BINANCE_NOT_REQUIRED,
        )
    )


def filter_error(code: ErrorCode, filter_name: str, hint: str, location: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=code,
            message=f"Filter failure: {filter_name}",
            hint=hint,
            location=location,
            binance_code=BINANCE_FILTER,
        )
    )


def too_many_orders_error(symbol: str, limit: int) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.FILTER_MAX_NUM_ORDERS,
            message="Filter failure: MAX_NUM_ORDERS",
            hint=f"{symbol} allows {limit} open orders; cancel some before placing another",
            location="symbol",
            binance_code=BINANCE_MAX_ORDERS,
        )
    )


def too_many_algo_orders_error(symbol: str, limit: int) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.FILTER_MAX_NUM_ALGO_ORDERS,
            message="Filter failure: MAX_NUM_ALGO_ORDERS",
            hint=(
                f"{symbol} allows {limit} open stop or trailing orders; "
                "cancel one before placing another"
            ),
            location="symbol",
            binance_code=BINANCE_MAX_ORDERS,
        )
    )


def unknown_symbol_error(symbol: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.UNKNOWN_SYMBOL,
            message="Invalid symbol.",
            hint=f"{symbol} is not a known symbol; check the spelling, e.g. BTCUSDT",
            location="symbol",
            binance_code=BINANCE_UNKNOWN_SYMBOL,
        )
    )


def symbol_not_trading_error(symbol: str, status: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.SYMBOL_NOT_TRADING,
            message="This symbol is not trading.",
            hint=f"{symbol} has status {status}; orders need status TRADING",
            location="symbol",
        )
    )


def order_type_not_allowed_error(order_type: str, symbol: str, allowed: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.ORDER_TYPE_NOT_ALLOWED,
            message="Unsupported order combination",
            hint=f"{symbol} does not accept {order_type}; allowed types: {allowed}",
            location="type",
            binance_code=BINANCE_TYPE_NOT_ALLOWED,
        )
    )


def would_take_error(price: Decimal, best_price: Decimal) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.WOULD_TAKE,
            message="Order would immediately match and take.",
            hint=(
                f"price {fmt_decimal(price)} crosses the best price {fmt_decimal(best_price)}; "
                "move the LIMIT_MAKER price to the passive side of the book"
            ),
            location="price",
            binance_code=BINANCE_WOULD_MATCH,
        )
    )


def no_market_data_error(symbol: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.NO_MARKET_DATA,
            message="No market data for this symbol yet.",
            hint=f"{symbol} has no order book or trade yet; wait for the stream and place again",
            location="symbol",
        )
    )


def insufficient_balance_error(asset: str, required: Decimal, free: Decimal) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.INSUFFICIENT_BALANCE,
            message="Account has insufficient balance for requested action.",
            hint=(
                f"needs {fmt_decimal(required)} {asset}, free is {fmt_decimal(free)} {asset}; "
                "reduce the quantity, size by percent "
                "(for example percent=100 uses all that is free, rounded down to the step), "
                "or cancel open orders"
            ),
            binance_code=BINANCE_WOULD_MATCH,
            details={"asset": asset},
        )
    )


def locked_insufficient_error(asset: str, required: Decimal, locked: Decimal) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.INSUFFICIENT_BALANCE,
            message="Account has insufficient locked balance for requested action.",
            hint=(
                f"needs {fmt_decimal(required)} {asset} locked, "
                f"locked is {fmt_decimal(locked)} {asset}"
            ),
            binance_code=BINANCE_WOULD_MATCH,
            details={"asset": asset},
        )
    )


def locked_funds_error(asset: str, locked: Decimal) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.LOCKED_FUNDS,
            message="Funds are locked by open orders.",
            hint=f"{fmt_decimal(locked)} {asset} is locked; cancel open orders first",
            location="asset",
            details={"asset": asset},
        )
    )


def duplicate_client_order_id_error(client_order_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.DUPLICATE_CLIENT_ORDER_ID,
            message="Duplicate order sent.",
            hint=(
                f"client_order_id {client_order_id} is already used by an open order; "
                "send a new one"
            ),
            location="client_order_id",
            binance_code=BINANCE_DUPLICATE,
        )
    )


def order_not_found_error(order_id: int) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.ORDER_NOT_FOUND,
            message="Order does not exist.",
            hint=f"no order with id {order_id} in this account",
            location="order_id",
            binance_code=BINANCE_NO_SUCH_ORDER,
        )
    )


def order_not_open_error(order_id: int, status: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.ORDER_NOT_OPEN,
            message="Unknown order sent.",
            hint=(
                f"order {order_id} is {status}; only NEW or PARTIALLY_FILLED orders "
                "can be canceled or expired"
            ),
            location="order_id",
            binance_code=BINANCE_UNKNOWN_ORDER,
        )
    )


def reservation_exists_error(owner_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.RESERVATION_EXISTS,
            message="A reservation already exists.",
            hint=f"owner {owner_id} already has a reservation; release it first",
            location="owner_id",
        )
    )


def reservation_not_found_error(owner_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.RESERVATION_NOT_FOUND,
            message="No reservation exists.",
            hint=f"owner {owner_id} has no reservation",
            location="owner_id",
        )
    )


def reservation_has_locked_funds_error(owner_id: str, asset: str, locked: Decimal) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.RESERVATION_HAS_LOCKED_FUNDS,
            message="Reservation still has locked funds.",
            hint=(
                f"owner {owner_id} has {fmt_decimal(locked)} {asset} locked; "
                "cancel its open orders before release"
            ),
            location="owner_id",
            details={"asset": asset},
        )
    )


def algo_limit_error(location: str, message: str, hint: str) -> DomainError:
    """A TWAP or VP algo order outside its limits (F26 B1): duration, notional, minQty, counts."""
    return DomainError(
        ErrorInfo(
            code=ErrorCode.ALGO_LIMIT,
            message=message,
            hint=hint,
            location=location,
            binance_code=BINANCE_FILTER,
        )
    )
