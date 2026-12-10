"""Bar replay (F27): start a replay, reveal bars, read the chart, place and cancel paper orders,
and stop (which saves the run). Every response is the session state after the call; the same
session can be driven through MCP."""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.application.replay import ReplayRequest, ReplayService
from papertrading.application.runs import finite_decimal
from papertrading.domain.errors import DomainError, ErrorInfo

router = APIRouter()


class ReplayIn(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=30)
    timeframe: str = Field(..., min_length=1, max_length=10)
    start: int = Field(..., ge=0, description="ms since the epoch, UTC: first bar of the range")
    end: int = Field(..., ge=1, description="ms since the epoch, UTC: end of the range")
    initial_quote: float = 10000.0
    at: int | None = Field(None, description="ms: the bar the replay starts on")
    bar_magnifier: bool = False


class StepIn(BaseModel):
    n: int = Field(1, description="bars to reveal, 1 to 500")


class JumpIn(BaseModel):
    time: int = Field(..., description="ms since the epoch, UTC; the last bar at or before it")


def _service(api: ApiContext) -> ReplayService:
    if api.replay is None:
        raise DomainError(
            ErrorInfo(code="replay_unavailable", message="Replay is not available.", hint=None)
        )
    return api.replay


@router.post("/replay", summary="Start a bar replay on stored candles")
async def start_replay(body: ReplayIn, api: ApiDep) -> dict[str, Any]:
    view = await _service(api).start(
        ReplayRequest(
            symbol=body.symbol,
            timeframe=body.timeframe,
            start=body.start,
            end=body.end,
            initial_quote=finite_decimal("initial_quote", body.initial_quote),
            at=body.at,
            bar_magnifier=body.bar_magnifier,
        )
    )
    return view.to_dict()


@router.get("/replay/{replay_id}", summary="A replay's cursor, wallet, orders and equity")
async def get_replay(replay_id: str, api: ApiDep) -> dict[str, Any]:
    return (await _service(api).status(replay_id)).to_dict()


@router.get(
    "/replay/{replay_id}/fills",
    summary="The fills up to the cursor: time, side, quantity, price, fee, order id",
)
async def replay_fills(replay_id: str, api: ApiDep) -> dict[str, Any]:
    view = (await _service(api).status(replay_id)).to_dict()
    return {
        "replay_id": replay_id,
        "revealed": view["revealed"],
        "time": view["time"],
        "fills": view["fill_rows"],
    }


@router.post("/replay/{replay_id}/step", summary="Reveal the next bars")
async def step_replay(replay_id: str, body: StepIn, api: ApiDep) -> dict[str, Any]:
    return (await _service(api).step(replay_id, body.n)).to_dict()


@router.post("/replay/{replay_id}/jump", summary="Reveal bars up to a time (forward only)")
async def jump_replay(replay_id: str, body: JumpIn, api: ApiDep) -> dict[str, Any]:
    return (await _service(api).jump(replay_id, body.time)).to_dict()


@router.get("/replay/{replay_id}/bars", summary="The last revealed bars with indicators")
async def replay_bars(
    replay_id: str,
    api: ApiDep,
    limit: int = 50,
    to: int | None = None,
    indicators: str = "",
) -> dict[str, Any]:
    names = [name.strip() for name in indicators.split(",") if name.strip()]
    view = await _service(api).bars(replay_id, limit, to, names)
    return view.to_dict()


@router.post("/replay/{replay_id}/orders", summary="Place a paper order at the cursor")
async def place_replay_order(replay_id: str, api: ApiDep, body: dict[str, Any]) -> dict[str, Any]:
    return (await _service(api).place_order(replay_id, body)).to_dict()


@router.delete("/replay/{replay_id}/orders/{order_id}", summary="Cancel an open replay order")
async def cancel_replay_order(replay_id: str, order_id: int, api: ApiDep) -> dict[str, Any]:
    return (await _service(api).cancel_order(replay_id, order_id)).to_dict()


@router.post("/replay/{replay_id}/stop", summary="Stop a replay and save its run")
async def stop_replay(replay_id: str, api: ApiDep) -> dict[str, Any]:
    return (await _service(api).stop(replay_id)).to_dict()
