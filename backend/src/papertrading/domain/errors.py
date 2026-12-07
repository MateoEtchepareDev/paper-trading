from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum


class ErrorCode(StrEnum):
    ORDER_SHAPE = "order_shape"
    UNKNOWN_SYMBOL = "unknown_symbol"
    SYMBOL_NOT_TRADING = "symbol_not_trading"
    ORDER_TYPE_NOT_ALLOWED = "order_type_not_allowed"
    FILTER_PRICE = "filter_price"
    FILTER_LOT_SIZE = "filter_lot_size"
    FILTER_MARKET_LOT_SIZE = "filter_market_lot_size"
    FILTER_NOTIONAL = "filter_notional"
    FILTER_MIN_NOTIONAL = "filter_min_notional"
    WOULD_TAKE = "would_take"
    INSUFFICIENT_BALANCE = "insufficient_balance"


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


def insufficient_balance_error(asset: str, required: Decimal, free: Decimal) -> DomainError:
    return DomainError(
        ErrorInfo(
            code=ErrorCode.INSUFFICIENT_BALANCE,
            message="Account has insufficient balance for requested action.",
            hint=(
                f"needs {fmt_decimal(required)} {asset}, free is {fmt_decimal(free)} {asset}; "
                "reduce the quantity or cancel open orders"
            ),
            binance_code=BINANCE_WOULD_MATCH,
            details={"asset": asset},
        )
    )
