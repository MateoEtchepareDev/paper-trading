"""Paper orders, fills and positions (manual source). Same order API as the MCP tools."""

from fastapi import APIRouter, Query

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.paper import (
    fill_out,
    order_out,
    paper_trading,
    parse_decimal,
    position_out,
)
from papertrading.adapters.inbound.rest.schemas import (
    CancelOut,
    FillOut,
    OrderOut,
    PlaceOrderIn,
    PositionOut,
)
from papertrading.application.parsing import parse_member, parse_optional
from papertrading.application.trading import PlaceArgs
from papertrading.domain.errors import fmt_decimal
from papertrading.domain.models import OrderSource, OrderType, Side, TimeInForce

router = APIRouter()
STATUSES = ("open", "history", "trades")


def _args(body: PlaceOrderIn) -> PlaceArgs:
    return PlaceArgs(
        symbol=body.symbol.upper(),
        side=parse_member(Side, "side", body.side),
        type=parse_optional(OrderType, "type", body.type),
        quantity=parse_decimal("quantity", body.quantity),
        quote=parse_decimal("quote", body.quote),
        percent=parse_decimal("percent", body.percent),
        price=parse_decimal("price", body.price),
        stop=parse_decimal("stop", body.stop),
        take_profit=parse_decimal("take_profit", body.take_profit),
        trailing_bips=body.trailing_bips,
        tif=parse_optional(TimeInForce, "tif", body.tif),
        source=OrderSource.MANUAL,
        client_order_id=body.client_order_id,
    )


@router.post("/orders", response_model=list[OrderOut], summary="Place a paper order")
async def place_order(api: ApiDep, body: PlaceOrderIn) -> list[OrderOut]:
    trading, _ = paper_trading(api)
    orders = await trading.place(_args(body))
    return [order_out(o, trading.lock_of(o.order_id)) for o in orders]


@router.get("/orders", response_model=list[OrderOut], summary="Open orders, history or trades")
async def list_orders(
    api: ApiDep,
    status: str = Query("open", pattern="^(open|history)$"),
    symbol: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[OrderOut]:
    trading, _ = paper_trading(api)
    orders = await trading.orders(status, symbol and symbol.upper(), limit, offset)
    return [order_out(o, trading.lock_of(o.order_id)) for o in orders]


@router.get("/orders/{order_id}", response_model=OrderOut, summary="One order by id")
async def get_order(api: ApiDep, order_id: int) -> OrderOut:
    trading, _ = paper_trading(api)
    order = await trading.order(order_id)
    return order_out(order, trading.lock_of(order_id))


@router.delete("/orders/{order_id}", response_model=CancelOut, summary="Cancel one order")
async def cancel_order(api: ApiDep, order_id: int) -> CancelOut:
    trading, _ = paper_trading(api)
    result = await trading.cancel(order_id)
    return CancelOut(
        canceled=[order_out(o, None) for o in result.orders],
        released={a: fmt_decimal(v) for a, v in result.released.items()},
    )


@router.delete("/orders", response_model=CancelOut, summary="Cancel all open orders")
async def cancel_all(api: ApiDep, symbol: str | None = None) -> CancelOut:
    trading, _ = paper_trading(api)
    result = await trading.cancel_all(symbol and symbol.upper())
    return CancelOut(
        canceled=[order_out(o, None) for o in result.orders],
        released={a: fmt_decimal(v) for a, v in result.released.items()},
    )


@router.get("/fills", response_model=list[FillOut], summary="Trades, newest first")
async def list_fills(
    api: ApiDep,
    symbol: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[FillOut]:
    trading, _ = paper_trading(api)
    fills = await trading.fills(symbol and symbol.upper(), limit, offset)
    return [fill_out(f) for f in fills]


@router.get("/positions", response_model=list[PositionOut], summary="Spot positions")
async def list_positions(api: ApiDep) -> list[PositionOut]:
    trading, _ = paper_trading(api)
    return [position_out(row) for row in await trading.positions()]
