"""Compare the three modes (F34): strategy runs, trade sessions and supervisor sessions on one
symbol, in one table, for the periods that overlap the window. Read only."""

from typing import Any

from fastapi import APIRouter, Query

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.routes.agents import _reports

router = APIRouter()


@router.get(
    "/compare/modes",
    summary="Strategy runs, trade and supervisor sessions on one symbol in one table",
)
async def compare_modes(
    api: ApiDep,
    symbol: str = Query(..., min_length=1, max_length=30),
    start: int = Query(..., ge=0, description="ms since the epoch, UTC"),
    end: int = Query(..., ge=1, description="ms since the epoch, UTC"),
    include_backtests: bool = Query(False),
) -> dict[str, Any]:
    return await _reports(api).compare(symbol, start, end, include_backtests)
