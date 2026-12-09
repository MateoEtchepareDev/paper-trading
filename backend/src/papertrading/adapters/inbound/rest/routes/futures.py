"""F25 futures settings per symbol (the person's, changed with the admin token) and the futures
part of a run: the settings it used, its final positions and its liquidations. The same calls
as the MCP tools set_futures_mode and get_positions."""

from typing import Any

from fastapi import APIRouter, Depends

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.schemas import FuturesLiveIn, FuturesSettingIn
from papertrading.adapters.inbound.rest.security import require_admin
from papertrading.application import futures_requests as live_futures
from papertrading.application.futures_backtest import run_futures_report
from papertrading.application.futures_settings import FuturesSettingsService
from papertrading.application.runs import run_not_found
from papertrading.domain.errors import DomainError, ErrorInfo

router = APIRouter()


def _service(api: ApiContext) -> FuturesSettingsService:
    service = api.services.futures_settings
    if service is None:
        raise DomainError(
            ErrorInfo(
                code="futures_unavailable",
                message="Futures settings are not configured.",
                hint="start the app with its database",
            )
        )
    return service


@router.get("/futures/settings/{symbol}", summary="Saved futures settings of a symbol")
def get_futures_settings(symbol: str, api: ApiDep) -> dict[str, Any]:
    return _service(api).defaults(symbol).as_dict()


@router.put(
    "/futures/settings/{symbol}",
    dependencies=[Depends(require_admin)],
    summary="Save futures settings of a symbol (admin, person only)",
)
def put_futures_settings(symbol: str, body: FuturesSettingIn, api: ApiDep) -> dict[str, Any]:
    saved = _service(api).save(
        symbol, body.leverage, body.margin_mode, body.position_mode, body.trigger_price_type
    )
    return saved.as_dict()


@router.put(
    "/futures/live/{symbol}",
    summary="Live futures settings of a symbol: leverage, margin and position mode, trigger",
)
async def put_live_futures(symbol: str, body: FuturesLiveIn, api: ApiDep) -> dict[str, Any]:
    live = live_futures.service(api.services.futures)
    return live_futures.apply_live_mode(
        live,
        symbol.upper(),
        body.leverage,
        body.margin_mode,
        body.position_mode,
        body.trigger_price_type,
    )


@router.get(
    "/runs/{run_id}/positions", summary="Futures settings, final positions and liquidations"
)
async def get_run_positions(run_id: str, api: ApiDep) -> dict[str, Any]:
    record = await api.services.registry.find(run_id)
    if record is None:
        raise run_not_found(run_id)
    return run_futures_report(record)
