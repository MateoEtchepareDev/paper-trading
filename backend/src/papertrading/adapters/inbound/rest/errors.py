"""Error envelope for REST: {"error": {"code", "message", "hint", "details"}} with a status code."""

import logging
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from papertrading.adapters.inbound.rest.schemas import ErrorBody, ErrorEnvelope
from papertrading.domain.errors import ErrorInfo

logger = logging.getLogger("papertrading.api")

NOT_FOUND_SUFFIX = "_not_found"
BAD_REQUEST_CODES = frozenset(
    {"invalid_request", "import_not_allowed", "order_args", "reasoning_too_long", "agent_limit"}
)
CONFLICT_CODES = frozenset(
    {
        "holdout_period",
        "holdout_off",
        "no_data",
        "agent_not_paused",
        "agent_paused",
        "agent_stopped",
        "agents_limit",
        "live_limit",
    }
)
UNAVAILABLE_CODES = frozenset(
    {"sandbox_unavailable", "data_unavailable", "trading_unavailable", "agents_unavailable"}
)
ORDER_CONFLICT_CODES = frozenset(
    {"order_not_open", "duplicate_client_order_id", "locked_funds", "reservation_exists"}
)
ORDER_CODE_PREFIXES = (
    "filter_",
    "order_",
    "insufficient_balance",
    "would_take",
    "symbol_",
    "unknown_symbol",
    "no_market_data",
    "locked_",
    "duplicate_",
)


def status_for(code: str) -> int:
    if code == "admin_required":
        return 401
    if code == "internal_error":
        return 500
    if code.endswith(NOT_FOUND_SUFFIX):
        return 404
    if code in CONFLICT_CODES:
        return 409
    if code in UNAVAILABLE_CODES:
        return 503
    if code in ORDER_CONFLICT_CODES:
        return 409
    if code in BAD_REQUEST_CODES or code.startswith("strategy_"):
        return 400
    if code.startswith(ORDER_CODE_PREFIXES):
        return 400
    # Any other domain error is the client's to fix. 500 is for unexpected exceptions only.
    return 400


def error_body(info: ErrorInfo) -> ErrorBody:
    details = {str(key): str(value) for key, value in info.details.items()}
    if info.location is not None:
        details.setdefault("location", info.location)
    return ErrorBody(code=str(info.code), message=info.message, hint=info.hint, details=details)


def error_response(status: int, info: ErrorInfo) -> JSONResponse:
    envelope = ErrorEnvelope(error=error_body(info))
    return JSONResponse(status_code=status, content=envelope.model_dump())


def domain_error_handler(request: Request, exc: Any) -> JSONResponse:
    info: ErrorInfo = exc.info
    return error_response(status_for(str(info.code)), info)


def validation_handler(request: Request, exc: Any) -> JSONResponse:
    problems = exc.errors()
    first = problems[0] if problems else {}
    loc = [str(part) for part in first.get("loc", ())]
    field = loc[-1] if loc else "request"
    info = ErrorInfo(
        code="invalid_request",
        message=f"Invalid '{field}'.",
        hint=str(first.get("msg", "check the request body and parameters")),
        location=field,
    )
    return error_response(400, info)


def http_error_handler(request: Request, exc: Any) -> JSONResponse:
    codes = {404: "not_found", 405: "method_not_allowed"}
    info = ErrorInfo(
        code=codes.get(exc.status_code, "http_error"),
        message=str(exc.detail),
        hint=None,
    )
    return error_response(exc.status_code, info)


def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error("unhandled error on %s", request.url.path, exc_info=exc)
    info = ErrorInfo(
        code="internal_error",
        message="The server could not finish the request.",
        hint="the server log has the details",
    )
    return error_response(500, info)
