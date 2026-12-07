"""U1: the strategy guide, timeframes, stored symbols, examples and the holdout state."""

from fastapi import APIRouter

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.schemas import GuideOut

router = APIRouter()


@router.get(
    "/guide",
    response_model=GuideOut,
    summary="Strategy guide, timeframes, stored symbols, examples and holdout state",
)
def get_guide(api: ApiDep) -> GuideOut:
    result = api.services.guide.execute()
    return GuideOut(
        guide=result.guide,
        timeframes=result.timeframes,
        symbols=result.symbols,
        holdout=result.holdout,
        holdout_pct=api.guard.holdout_pct(),
        examples=dict(result.examples),
    )
