"""F25 live futures requests shared by the MCP tools and the REST routes: the market check, the
order request built from the person's or the LLM's fields, the open and closed orders, and the
live settings of a symbol. The owner is the person's manual futures account."""

from decimal import Decimal
from typing import Any

from papertrading.application.futures_matching import FuturesLive, FuturesMatching
from papertrading.application.parsing import parse_member, parse_optional
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error
from papertrading.domain.exchange.futures import FuturesPosition, MarginMode, PositionMode
from papertrading.domain.models import (
    Order,
    OrderRequest,
    OrderSource,
    OrderType,
    Side,
    TimeInForce,
)

FUTURES_OWNER = "manual"
MARKETS = ("spot", "futures")
TRIGGERS = ("LAST", "MARK")
_LIMIT_TYPES = frozenset({OrderType.LIMIT, OrderType.LIMIT_MAKER, OrderType.STOP_LOSS_LIMIT})
_STOP_TYPES = frozenset({OrderType.STOP_LOSS, OrderType.STOP_LOSS_LIMIT, OrderType.TAKE_PROFIT})


def check_market(market: str) -> str:
    if market not in MARKETS:
        raise shape_error("market", "market must be spot or futures")
    return market


def service(futures: FuturesLive | None) -> FuturesMatching:
    if futures is None:
        raise DomainError(
            ErrorInfo(
                code="futures_unavailable",
                message="Live futures are not configured.",
                hint="start the app with its database",
            )
        )
    return futures.service


def _default_type(price: Decimal | None, stop: Decimal | None) -> OrderType:
    if stop is not None:
        return OrderType.STOP_LOSS_LIMIT if price is not None else OrderType.STOP_LOSS
    return OrderType.LIMIT if price is not None else OrderType.MARKET


def build_request(
    symbol: str,
    side: str,
    kind: str | None,
    quantity: Decimal | None,
    price: Decimal | None,
    stop: Decimal | None,
    tif: str | None,
    reduce_only: bool,
    position_side: str,
) -> OrderRequest:
    if quantity is None:
        raise shape_error("quantity", "futures orders take a quantity")
    order_type = parse_optional(OrderType, "type", kind) or _default_type(price, stop)
    time_in_force = parse_optional(TimeInForce, "tif", tif)
    if time_in_force is None and order_type in _LIMIT_TYPES:
        time_in_force = TimeInForce.GTC
    return OrderRequest(
        symbol=symbol.upper(),
        side=parse_member(Side, "side", side),
        type=order_type,
        quantity=quantity,
        price=price if order_type in _LIMIT_TYPES or price is not None else None,
        stop_price=stop if order_type in _STOP_TYPES else None,
        time_in_force=time_in_force,
        source=OrderSource.LLM,
        reduce_only=reduce_only,
        position_side=position_side.upper(),
    )


def closing_request(
    position: FuturesPosition, one_way: bool, source: OrderSource, source_id: str
) -> OrderRequest:
    """The reduce-only market order that closes a leg (a session's or a run's close)."""
    return OrderRequest(
        symbol=position.symbol,
        side=Side.SELL if position.size > 0 else Side.BUY,
        type=OrderType.MARKET,
        quantity=abs(position.size),
        reduce_only=True,
        position_side="BOTH" if one_way else position.side.value,
        source=source,
        source_id=source_id,
    )


def open_or_closed(futures: FuturesMatching, status: str, symbol: str | None) -> list[Order]:
    account = futures.account(FUTURES_OWNER)
    if status == "open":
        return account.open_orders(symbol)
    return [o for o in account.history() if symbol is None or o.symbol == symbol]


def apply_live_mode(
    futures: FuturesMatching,
    symbol: str,
    leverage: int | None,
    margin_mode: str | None,
    position_mode: str | None,
    trigger_price_type: str | None,
) -> dict[str, Any]:
    """Apply the given live settings of `symbol` (None leaves one as it is) and return them."""
    if leverage is not None:
        futures.set_leverage(FUTURES_OWNER, symbol, leverage)
    if trigger_price_type is not None:
        trigger = trigger_price_type.upper()
        if trigger not in TRIGGERS:
            raise shape_error("trigger_price_type", "trigger_price_type must be LAST or MARK")
        futures.set_trigger_price_type(FUTURES_OWNER, symbol, trigger)
    if margin_mode is not None:
        mode = parse_member(MarginMode, "margin_mode", margin_mode)
        futures.set_margin_mode(FUTURES_OWNER, symbol, mode)
    if position_mode is not None:
        mode_position = parse_member(PositionMode, "position_mode", position_mode)
        futures.set_position_mode(FUTURES_OWNER, mode_position)
    return live_settings(futures, symbol)


def live_settings(futures: FuturesMatching, symbol: str) -> dict[str, Any]:
    account = futures.account(FUTURES_OWNER)
    return {
        "symbol": symbol,
        "leverage": account.leverage(symbol),
        "margin_mode": account.margin_mode(symbol).value,
        "position_mode": account.position_mode.value,
        "trigger_price_type": account.trigger_price_type(symbol),
    }
