"""Spot order lists (F26 A1): OTO (a working order and one pending order) and OTOCO (a working
order and a pending OCO pair). The pending orders are placed only when the working order is fully
filled, so the funds of the pending sell come from the working buy's fill (or the reverse)."""

from collections.abc import Sequence
from decimal import Decimal

from papertrading.domain.errors import fmt_decimal, shape_error
from papertrading.domain.models import OrderRequest, OrderType, Side

_ZERO = Decimal("0")
_ONE = Decimal("1")

WORKING_TYPES = frozenset({OrderType.LIMIT, OrderType.LIMIT_MAKER})
OTO_PENDING_TYPES = frozenset(
    {
        OrderType.LIMIT,
        OrderType.MARKET,
        OrderType.STOP_LOSS,
        OrderType.STOP_LOSS_LIMIT,
        OrderType.TAKE_PROFIT,
        OrderType.TAKE_PROFIT_LIMIT,
        OrderType.LIMIT_MAKER,
    }
)
OTOCO_ABOVE_TYPES = frozenset(
    {
        OrderType.LIMIT_MAKER,
        OrderType.TAKE_PROFIT,
        OrderType.TAKE_PROFIT_LIMIT,
        OrderType.STOP_LOSS,
        OrderType.STOP_LOSS_LIMIT,
    }
)
OTOCO_BELOW_TYPES = frozenset(
    {
        OrderType.STOP_LOSS,
        OrderType.STOP_LOSS_LIMIT,
        OrderType.TAKE_PROFIT,
        OrderType.TAKE_PROFIT_LIMIT,
    }
)


def check_shape(working: OrderRequest, pending: Sequence[OrderRequest]) -> None:
    """Refuse a list that Binance would refuse: working type, pending types and sides, and the
    quantities. One pending order is an OTO; two are an OTOCO's pending OCO pair."""
    if working.type not in WORKING_TYPES:
        raise shape_error(
            "workingType",
            f"an OTO or OTOCO working order is LIMIT or LIMIT_MAKER; got {working.type}",
        )
    if working.price is None:
        raise shape_error("price", "the working order needs price")
    if working.quantity is None or working.quote_order_qty is not None:
        raise shape_error("quantity", "the working order needs quantity, not quoteOrderQty")
    if len(pending) == 1:
        _check_pending(working, pending[0], "pendingType", OTO_PENDING_TYPES)
    elif len(pending) == 2:
        _check_pending(working, pending[0], "pendingAboveType", OTOCO_ABOVE_TYPES)
        _check_pending(working, pending[1], "pendingBelowType", OTOCO_BELOW_TYPES)
    else:
        raise shape_error("pendingType", "a list has one pending order (OTO) or an OCO pair")


def _check_pending(
    working: OrderRequest, pending: OrderRequest, field: str, allowed: frozenset[OrderType]
) -> None:
    if pending.type not in allowed:
        names = ", ".join(sorted(str(t) for t in allowed))
        raise shape_error(field, f"the pending type must be one of {names}; got {pending.type}")
    if pending.side is working.side:
        raise shape_error("pendingSide", "the pending order is on the opposite side of the working")
    if pending.symbol != working.symbol:
        raise shape_error("symbol", "the pending order must be on the working order's symbol")
    if pending.quote_order_qty is not None:
        raise shape_error(
            "pendingQuoteOrderQty", "a pending order of a list takes quantity, not quoteOrderQty"
        )
    if pending.quantity is None:
        raise shape_error("pendingQuantity", "the pending order needs quantity")


def check_funding(
    working: OrderRequest,
    needs: Sequence[tuple[str, Decimal]],
    base: str,
    quote: str,
    fee_rate: Decimal,
) -> None:
    """The working order's fill must pay for each pending order, even after the fee of the fill
    (the fee is taken from the asset received, at the higher of the maker and taker rates)."""
    if working.side is Side.BUY:
        asset, got = base, _net(working.quantity, fee_rate)
    else:
        value = (working.price or _ZERO) * (working.quantity or _ZERO)
        asset, got = quote, _net(value, fee_rate)
    for need_asset, need in needs:
        if need_asset != asset or need > got:
            raise shape_error(
                "pendingQuantity",
                f"the pending order needs {fmt_decimal(need)} {need_asset}; the working order's "
                f"fill gives at least {fmt_decimal(got)} {asset} after the fee",
            )


def _net(amount: Decimal | None, fee_rate: Decimal) -> Decimal:
    return (amount or _ZERO) * (_ONE - fee_rate)
