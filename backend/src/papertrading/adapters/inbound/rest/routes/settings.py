"""Settings: the holdout share, frozen cutoffs, attempt epoch and limits. Reading needs no token;
changing the share and resetting attempts are person-only and need the admin token."""

from fastapi import APIRouter, Depends

from papertrading.adapters.inbound.rest.context import ApiContext, ApiDep
from papertrading.adapters.inbound.rest.schemas import (
    CutoffOut,
    HoldoutSettingIn,
    LimitsOut,
    SettingsOut,
)
from papertrading.adapters.inbound.rest.security import require_admin

router = APIRouter()


def _settings(api: ApiContext) -> SettingsOut:
    return SettingsOut(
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
def get_settings(api: ApiDep) -> SettingsOut:
    return _settings(api)


@router.put(
    "/settings/holdout",
    response_model=SettingsOut,
    dependencies=[Depends(require_admin)],
    summary="Set the holdout share (admin); clears the frozen cutoffs",
)
def set_holdout(api: ApiDep, body: HoldoutSettingIn) -> SettingsOut:
    api.guard.set_holdout_pct(body.holdout_pct)
    return _settings(api)


@router.post(
    "/settings/attempts/reset",
    response_model=SettingsOut,
    dependencies=[Depends(require_admin)],
    summary="Start a new attempts epoch (admin); old attempts stay in the database",
)
def reset_attempts(api: ApiDep) -> SettingsOut:
    api.guard.reset_attempts()
    return _settings(api)
