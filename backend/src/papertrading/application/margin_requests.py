"""F28 phase A live margin requests shared by the MCP tools and the REST routes: the order request
built from the person's or the LLM's fields (spot order types, on the cross account), and the open
and closed orders. Market margin is the cross account; isolated pairs are not live yet."""

from decimal import Decimal

from papertrading.application.margin_orders import MarginOrders
from papertrading.application.parsing import parse_member, parse_optional
from papertrading.domain.errors import shape_error
from papertrading.domain.exchange.margin_errors import MarginErrorCode, margin_error
from papertrading.domain.models import (
    STOP_TYPES,
    Order,
    OrderRequest,
    OrderSource,
    OrderType,
    Side,
    TimeInForce,
)

_TIF_TYPES = frozenset({OrderType.LIMIT, OrderType.STOP_LOSS_LIMIT})


def service(orders: MarginOrders | None) -> MarginOrders:
    if orders is None:
        raise margin_error(
            MarginErrorCode.LIVE_UNAVAILABLE,
            "Live margin orders are not configured.",
            "start the app with its database",
            None,
        )
    return orders


def _default_type(price: Decimal | None, stop: Decimal | None) -> OrderType:
    if stop is not None:
        return OrderType.STOP_LOSS_LIMIT if price is not None else OrderType.STOP_LOSS
    return OrderType.LIMIT if price is not None else OrderType.MARKET


def build_request(
    symbol: str,
    side: str,
    kind: str | None,
    quantity: Decimal | None,
    quote: Decimal | None,
    price: Decimal | None,
    stop: Decimal | None,
    tif: str | None,
) -> OrderRequest:
    """A margin order: a quantity or a quote amount (quote_order_qty), with a price and a stop
    where the type takes them. The account checks the rest when it places the order."""
    if quantity is None and quote is None:
        raise shape_error("quantity", "margin orders take a quantity, or quote for a market order")
    if quantity is not None and quote is not None:
        raise shape_error("quote", "give quantity or quote, not both")
    order_type = parse_optional(OrderType, "type", kind) or _default_type(price, stop)
    time_in_force = parse_optional(TimeInForce, "tif", tif)
    if time_in_force is None and order_type in _TIF_TYPES:
        time_in_force = TimeInForce.GTC
    return OrderRequest(
        symbol=symbol.upper(),
        side=parse_member(Side, "side", side),
        type=order_type,
        quantity=quantity,
        quote_order_qty=quote,
        price=price,
        stop_price=stop if order_type in STOP_TYPES else None,
        time_in_force=time_in_force,
        source=OrderSource.LLM,
    )


def listed(orders: MarginOrders, status: str, symbol: str | None) -> list[Order]:
    """Open orders, or the history (every closed order), of the cross account."""
    if status == "open":
        return orders.open_orders(symbol)
    return orders.history(symbol)
