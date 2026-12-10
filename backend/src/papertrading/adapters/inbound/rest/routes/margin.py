"""F28 phase A margin account: the cross account, or the isolated account of a USDT pair. Borrow,
repay and transfers are the same commands the MCP tools send."""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query

from papertrading.adapters.inbound.rest.context import ApiDep
from papertrading.adapters.inbound.rest.paper import parse_decimal
from papertrading.adapters.inbound.rest.schemas import MarginIn, MarginTransferIn
from papertrading.application.margin import MarginService, MarginSpec
from papertrading.application.parsing import parse_member
from papertrading.domain.errors import DomainError, ErrorInfo, shape_error
from papertrading.domain.exchange.futures import MarginMode

router = APIRouter()


def _margin(api: ApiDep) -> MarginService:
    service = api.services.margin
    if service is None:
        raise DomainError(
            ErrorInfo(
                code="margin_unavailable",
                message="The margin account is not available in this build.",
                hint="Start the app with the margin service wired",
            )
        )
    return service


def _spec(mode: str, symbol: str | None, leverage: int | None) -> MarginSpec:
    return MarginSpec(
        mode=parse_member(MarginMode, "mode", mode),
        leverage=leverage,
        symbol=None if symbol is None else symbol.strip().upper(),
    )


def _amount(value: str) -> Decimal:
    amount = parse_decimal("amount", value)
    if amount is None or amount <= Decimal("0"):
        raise shape_error("amount", "amount must be greater than 0")
    return amount


@router.get("/margin", summary="The margin account: level, status, debt and interest")
async def get_margin(
    api: ApiDep,
    mode: str = "CROSS",
    symbol: str | None = None,
    leverage: int | None = Query(None, ge=1),
) -> dict[str, Any]:
    return await _margin(api).view(_spec(mode, symbol, leverage))


@router.post("/margin/transfer", summary="Move an asset between spot and the margin account")
async def transfer(api: ApiDep, body: MarginTransferIn) -> dict[str, Any]:
    spec = _spec(body.mode, body.symbol, body.leverage)
    return await _margin(api).transfer(
        spec, body.asset.upper(), _amount(body.amount), body.to_margin
    )


@router.post("/margin/borrow", summary="Borrow an asset into the margin account")
async def borrow(api: ApiDep, body: MarginIn) -> dict[str, Any]:
    spec = _spec(body.mode, body.symbol, body.leverage)
    return await _margin(api).borrow(spec, body.asset.upper(), _amount(body.amount))


@router.post("/margin/repay", summary="Repay a borrowed asset from the margin account")
async def repay(api: ApiDep, body: MarginIn) -> dict[str, Any]:
    spec = _spec(body.mode, body.symbol, body.leverage)
    return await _margin(api).repay(spec, body.asset.upper(), _amount(body.amount))
