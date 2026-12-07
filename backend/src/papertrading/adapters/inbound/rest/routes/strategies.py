"""U3 and U4: validate a strategy without saving, save a named version, and read versions."""

from typing import Annotated

from fastapi import APIRouter, Path

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.errors import error_body
from papertrading.adapters.inbound.rest.schemas import (
    SaveIn,
    SaveOut,
    StrategyDetailOut,
    StrategySummaryOut,
    StrategyVersionOut,
    ValidateIn,
    ValidationOut,
)
from papertrading.domain.errors import DomainError

router = APIRouter()


@router.get(
    "/strategies",
    response_model=list[StrategySummaryOut],
    summary="Saved strategy names, latest version and number of versions",
)
async def list_strategies(api: ApiDep) -> list[StrategySummaryOut]:
    rows = await api.services.strategies.summaries()
    return [
        StrategySummaryOut(
            name=row.name, latest=row.latest, versions=row.versions, last_saved=row.last_saved
        )
        for row in rows
    ]


@router.post(
    "/strategies/validate",
    response_model=ValidationOut,
    summary="Check that a strategy loads and runs on the last 300 stored candles; saves nothing",
)
async def validate_strategy(api: ApiDep, body: ValidateIn) -> ValidationOut:
    result = await api.services.validate.execute(
        body.code, body.symbol, body.timeframe, body.params
    )
    if result.error is not None:
        raise DomainError(result.error)
    return ValidationOut(
        ok=result.ok,
        params=dict(result.params),
        warmup=result.warmup,
        bars=result.bars,
        intents=result.intents,
        rejected=[error_body(info) for info in result.rejected],
        note=result.note,
    )


@router.post(
    "/strategies",
    response_model=SaveOut,
    summary="Save a named strategy version; the same code again changes nothing",
)
async def save_strategy(api: ApiDep, body: SaveIn) -> SaveOut:
    result = await api.services.strategies.save(body.name, body.code, body.note)
    return SaveOut(
        name=result.name,
        version=result.version,
        created=result.created,
        params=dict(result.params),
        warmup=result.warmup,
    )


@router.get(
    "/strategies/{name}",
    response_model=list[StrategyVersionOut],
    summary="All saved versions of a strategy",
)
async def list_versions(api: ApiDep, name: str) -> list[StrategyVersionOut]:
    versions = await api.services.strategies.versions(name)
    return [
        StrategyVersionOut(
            name=v.name, version=v.version, code_hash=v.code_hash, note=v.note, saved_at=v.saved_at
        )
        for v in versions
    ]


@router.get(
    "/strategies/{name}/{version}",
    response_model=StrategyDetailOut,
    summary="One saved version: its code and parameters",
)
async def get_version(
    api: ApiDep, name: str, version: Annotated[int, Path(ge=1)]
) -> StrategyDetailOut:
    detail = await api.services.strategies.detail(name, version)
    found = detail.version
    return StrategyDetailOut(
        name=found.name,
        version=found.version,
        code_hash=found.code_hash,
        note=found.note,
        saved_at=found.saved_at,
        code=detail.code,
        params=dict(detail.params),
        warmup=detail.warmup,
    )
