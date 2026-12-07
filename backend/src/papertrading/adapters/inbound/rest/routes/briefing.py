"""Agent mode (F30): GET /api/briefing, the same briefing as the get_briefing MCP tool. Returns the
text plus the structured values, so the web app and tests can check the numbers it shows."""

from typing import Any

from fastapi import APIRouter, Query

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.application.briefing import DEFAULT_MAX_TOKENS
from papertrading.domain.errors import DomainError, ErrorInfo

router = APIRouter()


@router.get("/briefing", summary="Market briefing for 1 to 3 symbols (agent mode)")
async def get_briefing(
    api: ApiDep,
    symbols: str = Query(..., description="Comma-separated, for example BTCUSDT,ETHUSDT"),
    timeframe: str = "15m",
    account: bool = True,
    detail: str | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    service = api.services.briefing
    if service is None:
        raise DomainError(
            ErrorInfo(
                code="briefing_unavailable",
                message="The market briefing is not available in this build.",
                hint="Start the app with the paper trading services wired",
            )
        )
    result = await service.briefing(symbols.split(","), timeframe, account, detail, max_tokens)
    return result.payload()
