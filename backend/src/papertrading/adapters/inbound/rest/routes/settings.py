"""Settings: the holdout share, frozen cutoffs, attempt epoch and limits. Reading needs no token;
changing the share and resetting attempts are person-only and need the admin token."""

from typing import Any

from fastapi import APIRouter, Depends, Request

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.paper import fee_settings
from papertrading.adapters.inbound.rest.schemas import (
    Body,
    CutoffOut,
    FeeSettingIn,
    FeesOut,
    HoldoutSettingIn,
    LimitsOut,
    SettingsOut,
)
from papertrading.adapters.inbound.rest.security import is_admin_cookie, require_admin
from papertrading.application.model_settings import ModelSettingsService
from papertrading.domain.errors import DomainError, ErrorInfo, fmt_decimal
from papertrading.domain.exchange.fees import FeeSchedule

router = APIRouter()


def _fees(api: ApiContext) -> FeesOut:
    standard = FeeSchedule()
    use_bnb = api.services.fees.use_bnb() if api.services.fees is not None else False
    return FeesOut(
        use_bnb=use_bnb,
        maker=fmt_decimal(standard.maker),
        taker=fmt_decimal(standard.taker),
    )


def _settings(api: ApiContext, request: Request) -> SettingsOut:
    return SettingsOut(
        admin=is_admin_cookie(request),
        fees=_fees(api),
        holdout_pct=api.guard.holdout_pct(),
        holdout=api.guard.describe(),
        cutoffs=[
            CutoffOut(symbol=symbol, timeframe=timeframe, cutoff=cutoff)
            for symbol, timeframe, cutoff in api.guard.cutoffs()
        ],
        attempts_epoch=api.guard.epoch(),
        limits=LimitsOut(
            max_live_runs=api.services.max_live_runs,
            backtest_max_wait_s=api.services.max_wait_s,
        ),
    )


@router.get("/settings", response_model=SettingsOut, summary="Holdout, attempts and limits")
def get_settings(api: ApiDep, request: Request) -> SettingsOut:
    return _settings(api, request)


@router.put(
    "/settings/holdout",
    response_model=SettingsOut,
    dependencies=[Depends(require_admin)],
    summary="Set the holdout share (admin); clears the frozen cutoffs",
)
def set_holdout(api: ApiDep, body: HoldoutSettingIn, request: Request) -> SettingsOut:
    api.guard.set_holdout_pct(body.holdout_pct)
    return _settings(api, request)


@router.put(
    "/settings/fees",
    response_model=SettingsOut,
    dependencies=[Depends(require_admin)],
    summary="Pay fees in BNB or not (admin); applies from the next fill",
)
def set_fees(api: ApiDep, body: FeeSettingIn, request: Request) -> SettingsOut:
    fee_settings(api).set_use_bnb(body.use_bnb)
    return _settings(api, request)


@router.post(
    "/settings/attempts/reset",
    response_model=SettingsOut,
    dependencies=[Depends(require_admin)],
    summary="Start a new attempts epoch (admin); old attempts stay in the database",
)
def reset_attempts(api: ApiDep, request: Request) -> SettingsOut:
    api.guard.reset_attempts()
    return _settings(api, request)


class ModelSettingsIn(Body):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    context: int | None = None
    temperature: float | None = None
    timeout_s: float | None = None
    max_concurrent: int | None = None
    calls_per_day: int | None = None
    tokens_per_day: int | None = None
    builtin_enabled: bool | None = None
    api_key: str | None = None


def _model(api: ApiContext) -> ModelSettingsService:
    service = api.services.model_settings
    if service is None:
        raise DomainError(
            ErrorInfo(
                code="model_unavailable",
                message="The model connection is not configured.",
                hint="start the app with its database",
            )
        )
    return service


@router.get("/settings/model", summary="Model connection (no key; the key shows as set or none)")
def get_model(api: ApiDep) -> dict[str, Any]:
    return _model(api).view()


@router.put(
    "/settings/model",
    dependencies=[Depends(require_admin)],
    summary='Change the model connection (admin, person only); api_key "" clears the key',
)
def put_model(api: ApiDep, body: ModelSettingsIn) -> dict[str, Any]:
    changes = body.model_dump(exclude_none=True)
    return _model(api).update(changes)


@router.post(
    "/settings/model/test",
    dependencies=[Depends(require_admin)],
    summary="Probe the model: latency and whether tool calling works (admin)",
)
async def test_model(api: ApiDep) -> dict[str, Any]:
    return await _model(api).probe()
