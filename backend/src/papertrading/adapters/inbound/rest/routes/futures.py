"""F25 futures settings per symbol (the person's, changed with the admin token) and the futures
part of a run: the settings it used, its final positions and its liquidations. The same calls
as the MCP tools set_futures_mode and get_positions."""

from typing import Any

from fastapi import APIRouter, Depends

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.schemas import BracketsIn, FuturesLiveIn, FuturesSettingIn
from papertrading.adapters.inbound.rest.security import require_admin
from papertrading.application import futures_requests as live_futures
from papertrading.application.futures_backtest import run_futures_report
from papertrading.application.futures_brackets import BracketService
from papertrading.application.futures_matching import FuturesMatching
from papertrading.application.futures_settings import FuturesSettingsService
from papertrading.application.runs import run_not_found
from papertrading.domain.errors import DomainError, ErrorInfo

router = APIRouter()


def _unavailable(what: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="futures_unavailable",
            message=f"{what} are not configured.",
            hint="start the app with its database",
        )
    )


def _live(api: ApiContext) -> FuturesMatching:
    if api.services.futures is None:
        raise _unavailable("Live futures")
    return api.services.futures.service


def _brackets(api: ApiContext) -> BracketService:
    if api.services.brackets is None:
        raise _unavailable("Leverage brackets")
    return api.services.brackets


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
    "/futures/live/{symbol}",
    summary="Live futures settings of a symbol, with the bracket's max leverage at its notional",
)
async def get_live_futures(symbol: str, api: ApiDep) -> dict[str, Any]:
    return live_futures.live_settings(_live(api), symbol.upper())


@router.get("/futures/account", summary="Futures cash, margin used, unrealised P&L and ratio")
async def get_futures_account(api: ApiDep) -> dict[str, Any]:
    return live_futures.account_out(_live(api))


@router.get("/futures/mark/{symbol}", summary="Mark price, funding rate and next funding time")
async def get_futures_mark(symbol: str, api: ApiDep) -> dict[str, Any]:
    return live_futures.mark_out(_live(api), symbol.upper())


@router.get("/futures/funding", summary="Funding charges of the futures account, newest first")
async def get_futures_funding(api: ApiDep, symbol: str | None = None) -> list[dict[str, Any]]:
    return live_futures.funding_out(_live(api), symbol and symbol.upper())


@router.get("/futures/brackets", summary="Leverage brackets: every table, approximate flags")
def get_brackets(api: ApiDep) -> dict[str, Any]:
    return _brackets(api).view()


@router.get("/futures/brackets/{symbol}", summary="Leverage brackets of one symbol")
def get_bracket(symbol: str, api: ApiDep) -> dict[str, Any]:
    return _brackets(api).table(symbol.upper())


@router.put(
    "/futures/brackets/{symbol}",
    dependencies=[Depends(require_admin)],
    summary="Save the leverage brackets of a symbol (admin, person only)",
)
def put_bracket(symbol: str, body: BracketsIn, api: ApiDep) -> dict[str, Any]:
    return _brackets(api).save(symbol.upper(), body.tiers)


@router.get(
    "/runs/{run_id}/positions", summary="Futures settings, final positions and liquidations"
)
async def get_run_positions(run_id: str, api: ApiDep) -> dict[str, Any]:
    record = await api.services.registry.find(run_id)
    if record is None:
        raise run_not_found(run_id)
    return run_futures_report(record)
