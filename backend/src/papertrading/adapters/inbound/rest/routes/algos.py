"""TWAP and VP algo orders (F26 B1). The same service as the MCP tools place_algo_order and
cancel_algo_order."""

from typing import Any

from fastapi import APIRouter

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.schemas import AlgoOrderIn
from papertrading.application import futures_requests as futures
from papertrading.application.algo_orders import AlgoService, unavailable, view
from papertrading.application.parsing import parse_optional
from papertrading.domain.algo import AlgoStatus, request_from_mapping
from papertrading.domain.errors import DomainError
from papertrading.domain.models import Order

router = APIRouter()


def _service(api: ApiDep) -> AlgoService:
    if api.services.algos is None:
        raise DomainError(unavailable().info)
    return api.services.algos


def _order_out(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "symbol": order.symbol,
        "side": str(order.side),
        "type": str(order.type),
        "status": str(order.status),
        "price": None if order.price is None else str(order.price),
        "orig_qty": str(order.orig_qty),
        "executed_qty": str(order.executed_qty),
        "source": str(order.source),
        "source_id": order.source_id,
    }


@router.post("/algo-orders", summary="Place a TWAP or VP algo order")
async def place_algo_order(api: ApiDep, body: AlgoOrderIn) -> dict[str, Any]:
    is_futures = futures.check_market(body.market) == "futures"
    fields = body.model_dump(exclude={"market"})
    request = request_from_mapping(fields, body.symbol.upper(), is_futures)
    state = await _service(api).place(request)
    return view(state)


@router.get("/algo-orders", summary="Algo orders, newest first")
async def list_algo_orders(api: ApiDep, status: str | None = None) -> list[dict[str, Any]]:
    wanted = parse_optional(AlgoStatus, "status", status)
    states = sorted(_service(api).states(wanted), key=lambda s: s.algo_id, reverse=True)
    return [view(state) for state in states]


@router.get("/algo-orders/{algo_id}", summary="One algo order")
async def get_algo_order(api: ApiDep, algo_id: int) -> dict[str, Any]:
    return view(_service(api).get(algo_id))


@router.get("/algo-orders/{algo_id}/orders", summary="The sub-orders of an algo order")
async def algo_sub_orders(api: ApiDep, algo_id: int) -> list[dict[str, Any]]:
    orders = await _service(api).child_orders(algo_id)
    return [_order_out(order) for order in orders]


@router.delete("/algo-orders/{algo_id}", summary="Cancel a working algo order")
async def cancel_algo_order(api: ApiDep, algo_id: int) -> dict[str, Any]:
    return view(await _service(api).cancel(algo_id))
