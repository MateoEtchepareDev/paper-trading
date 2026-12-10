"""F25 live futures through MCP: the text of the futures branch of place_order, cancel_order,
get_orders and get_positions, and set_futures_mode with live=true. The requests themselves are
in application/futures_requests.py, shared with REST."""

from papertrading.application.futures_matching import FuturesMatching
from papertrading.application.futures_requests import (
    FUTURES_OWNER,
    MARKETS,
    TRIGGERS,
    apply_live_mode,
    build_request,
    check_market,
    open_or_closed,
    place_manual,
    service,
    set_position_stops,
)
from papertrading.domain.errors import fmt_decimal, shape_error
from papertrading.domain.models import Order

__all__ = [
    "FUTURES_OWNER",
    "MARKETS",
    "TRIGGERS",
    "build_request",
    "check_market",
    "open_or_closed",
    "place_manual",
    "service",
    "set_position_stops",
]


def refuse_agent(agent_id: str | None) -> None:
    if agent_id is not None:
        raise shape_error(
            "agent_id", "agent sessions on futures are not available yet; omit agent_id"
        )


def order_text(order: Order) -> str:
    qty = fmt_decimal(order.orig_qty)
    return (
        f"futures order {order.order_id} {order.symbol} {order.side} {order.type} {qty} "
        f"{order.status}"
    )


def positions_text(futures: FuturesMatching, symbol: str | None) -> str:
    rows = futures.account(FUTURES_OWNER).positions(symbol)
    lines = [
        f"{p.symbol} {p.side} size {fmt_decimal(p.size)} entry {fmt_decimal(p.entry_price)}"
        for p in rows
    ]
    return "\n".join(lines) or "no futures positions"


def set_live_mode(
    futures: FuturesMatching,
    symbol: str,
    leverage: int | None,
    margin_mode: str | None,
    position_mode: str | None,
    trigger_price_type: str | None = None,
) -> str:
    """Apply the given live settings of `symbol` and say what they are now."""
    settings = apply_live_mode(
        futures, symbol, leverage, margin_mode, position_mode, trigger_price_type
    )
    account = futures.account(FUTURES_OWNER)
    return (
        f"{symbol} live futures: {settings['leverage']}x {settings['margin_mode'].lower()}, "
        f"{settings['position_mode'].lower()}, trigger {account.trigger_price_type(symbol)}"
    )
