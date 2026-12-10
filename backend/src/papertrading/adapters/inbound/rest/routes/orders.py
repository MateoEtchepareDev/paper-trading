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
    FuturesPositionOut,
    LegIn,
    OrderListIn,
    OrderOut,
    PlaceOrderIn,
    PositionOut,
    PositionStopsIn,
)
from papertrading.application import futures_requests as futures
from papertrading.application import margin_requests as margin
from papertrading.application.parsing import parse_member, parse_optional
from papertrading.application.trading import LegArgs, ListArgs, PlaceArgs
from papertrading.domain.errors import fmt_decimal, shape_error
from papertrading.domain.exchange.futures_account import PositionView
from papertrading.domain.models import (
    OrderRequest,
    OrderSource,
    OrderType,
    Side,
    TimeInForce,
)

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


def _leg(body: LegIn, name: str) -> LegArgs:
    return LegArgs(
        type=parse_member(OrderType, f"{name}.type", body.type),
        quantity=parse_decimal(f"{name}.quantity", body.quantity),
        price=parse_decimal(f"{name}.price", body.price),
        stop=parse_decimal(f"{name}.stop", body.stop),
    )


def _futures_request(body: PlaceOrderIn) -> OrderRequest:
    refused = (body.quote, body.percent, body.trailing_bips)
    if any(value is not None for value in refused):
        raise shape_error("quote", "futures orders take quantity, price and stop")
    return futures.build_request(
        body.symbol,
        body.side,
        body.type,
        parse_decimal("quantity", body.quantity),
        parse_decimal("price", body.price),
        parse_decimal("stop", body.stop),
        body.tif,
        body.reduce_only,
        body.position_side,
        close_position=body.close_position,
        good_till_date=body.good_till_date,
        take_profit=parse_decimal("takeProfit", body.take_profit),
        stop_loss=parse_decimal("stopLoss", body.stop_loss),
        callback_rate=parse_decimal("callbackRate", body.callback_rate),
    )


def _futures(api: ApiDep) -> futures.FuturesMatching:
    return futures.service(api.services.futures)


def _margin_request(body: PlaceOrderIn) -> OrderRequest:
    if body.percent is not None or body.trailing_bips is not None:
        raise shape_error("percent", "margin orders take quantity or quote, price and stop")
    return margin.build_request(
        body.symbol,
        body.side,
        body.type,
        parse_decimal("quantity", body.quantity),
        parse_decimal("quote", body.quote),
        parse_decimal("price", body.price),
        parse_decimal("stop", body.stop),
        body.tif,
    )


def _margin(api: ApiDep) -> margin.MarginOrders:
    return margin.service(api.services.margin_orders)


@router.post("/orders", response_model=list[OrderOut], summary="Place a paper order")
async def place_order(api: ApiDep, body: PlaceOrderIn) -> list[OrderOut]:
    if futures.check_market(body.market) == "futures":
        request = _futures_request(body)
        order = await futures.place_manual(_futures(api), request)
        return [order_out(order, None)]
    if futures.check_market(body.market) == "margin":
        placed = await _margin(api).place(_margin_request(body))
        return [order_out(placed, None)]
    trading, _ = paper_trading(api)
    orders = await trading.place(_args(body))
    return [order_out(o, trading.lock_of(o.order_id)) for o in orders]


@router.post(
    "/positions/stops",
    response_model=list[OrderOut],
    summary="Attach a take profit and a stop loss to a live futures position",
)
async def position_stops(api: ApiDep, body: PositionStopsIn) -> list[OrderOut]:
    orders = futures.set_position_stops(
        _futures(api),
        body.symbol,
        body.position_side,
        parse_decimal("takeProfit", body.take_profit),
        parse_decimal("stopLoss", body.stop_loss),
    )
    return [order_out(o, None) for o in orders]


@router.post(
    "/orders/lists", response_model=list[OrderOut], summary="Place a spot OTO or OTOCO list"
)
async def place_list(api: ApiDep, body: OrderListIn) -> list[OrderOut]:
    trading, _ = paper_trading(api)
    args = ListArgs(
        symbol=body.symbol.upper(),
        side=parse_member(Side, "side", body.side),
        list_type=body.list_type.upper(),
        working=_leg(body.working, "working"),
        pending=tuple(_leg(leg, "pending") for leg in body.pending),
        tif=parse_optional(TimeInForce, "tif", body.tif),
        source=OrderSource.MANUAL,
    )
    orders = await trading.place_list(args)
    return [order_out(o, trading.lock_of(o.order_id)) for o in orders]


@router.get("/orders", response_model=list[OrderOut], summary="Open orders or history")
async def list_orders(
    api: ApiDep,
    status: str = Query("open", pattern="^(open|history)$"),
    symbol: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    market: str = "spot",
) -> list[OrderOut]:
    if futures.check_market(market) == "futures":
        listed = futures.open_or_closed(_futures(api), status, symbol and symbol.upper())
        return [order_out(o, None) for o in listed[offset : offset + limit]]
    if futures.check_market(market) == "margin":
        listed_margin = margin.listed(_margin(api), status, symbol and symbol.upper())
        return [order_out(o, None) for o in listed_margin[offset : offset + limit]]
    trading, _ = paper_trading(api)
    orders = await trading.orders(status, symbol and symbol.upper(), limit, offset)
    return [order_out(o, trading.lock_of(o.order_id)) for o in orders]


@router.get("/orders/{order_id}", response_model=OrderOut, summary="One order by id")
async def get_order(api: ApiDep, order_id: int, market: str = "spot") -> OrderOut:
    if futures.check_market(market) == "futures":
        return order_out(_futures(api).account(futures.FUTURES_OWNER).order(order_id), None)
    if futures.check_market(market) == "margin":
        return order_out(_margin(api).order(order_id), None)
    trading, _ = paper_trading(api)
    order = await trading.order(order_id)
    return order_out(order, trading.lock_of(order_id))


@router.delete("/orders/{order_id}", response_model=CancelOut, summary="Cancel one order")
async def cancel_order(api: ApiDep, order_id: int, market: str = "spot") -> CancelOut:
    if futures.check_market(market) == "futures":
        canceled = await _futures(api).cancel(futures.FUTURES_OWNER, order_id)
        return CancelOut(canceled=[order_out(canceled, None)], released={})
    if futures.check_market(market) == "margin":
        canceled_margin = await _margin(api).cancel(order_id)
        return CancelOut(canceled=[order_out(canceled_margin, None)], released={})
    trading, _ = paper_trading(api)
    result = await trading.cancel(order_id)
    return CancelOut(
        canceled=[order_out(o, None) for o in result.orders],
        released={a: fmt_decimal(v) for a, v in result.released.items()},
    )


@router.delete("/orders", response_model=CancelOut, summary="Cancel all open orders")
async def cancel_all(api: ApiDep, symbol: str | None = None, market: str = "spot") -> CancelOut:
    if futures.check_market(market) == "futures":
        raise shape_error("market", "futures: cancel one order by order_id")
    if futures.check_market(market) == "margin":
        orders_margin = _margin(api)
        canceled_all = [
            await orders_margin.cancel(o.order_id)
            for o in orders_margin.open_orders(symbol and symbol.upper())
        ]
        return CancelOut(canceled=[order_out(o, None) for o in canceled_all], released={})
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


@router.get(
    "/positions",
    response_model=list[PositionOut] | list[FuturesPositionOut],
    summary="Spot positions, or live futures positions with market=futures",
)
async def list_positions(
    api: ApiDep, market: str = "spot", symbol: str | None = None
) -> list[PositionOut] | list[FuturesPositionOut]:
    if futures.check_market(market) == "futures":
        views = _futures(api).position_views(futures.FUTURES_OWNER, symbol and symbol.upper())
        return [futures_position_out(v) for v in views]
    trading, _ = paper_trading(api)
    return [position_out(row) for row in await trading.positions()]


def futures_position_out(view: PositionView) -> FuturesPositionOut:
    return FuturesPositionOut(
        symbol=view.symbol,
        side=str(view.side),
        size=fmt_decimal(view.size),
        entry_price=fmt_decimal(view.entry),
        mark_price=fmt_decimal(view.mark),
        liquidation_price=None
        if view.liquidation_price is None
        else fmt_decimal(view.liquidation_price),
        margin_ratio=fmt_decimal(view.margin_ratio),
        margin=fmt_decimal(view.margin),
        leverage=view.leverage,
        unrealized_usdt=fmt_decimal(view.unrealised),
    )
