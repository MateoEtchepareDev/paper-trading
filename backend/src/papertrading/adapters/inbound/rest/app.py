"""Assembles the REST API: routers under /api, the error envelope, the docs and the root page."""

import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from papertrading.adapters.inbound.rest.context import ApiContext, get_api
from papertrading.adapters.inbound.rest.errors import (
    domain_error_handler,
    error_response,
    http_error_handler,
    unexpected_error_handler,
    validation_handler,
)
from papertrading.adapters.inbound.rest.routes import (
    agents,
    algos,
    bots,
    briefing,
    compare,
    data,
    events,
    futures,
    guide,
    live,
    margin,
    markets,
    orders,
    replay,
    runs,
    settings,
    strategies,
    sweeps,
    wallet,
)
from papertrading.adapters.inbound.rest.security import (
    admin_required_info,
    set_admin_cookie,
    token_matches,
)
from papertrading.adapters.inbound.rest.static import index_response
from papertrading.application.guard import GuardService
from papertrading.application.runs import CompareRuns, ListRuns
from papertrading.application.validate_holdout import ValidateOnHoldout
from papertrading.domain.errors import DomainError
from papertrading.services import Services, build_bot_service

API_PREFIX = "/api"
ROOT_TEXT = (
    "<!doctype html><title>Paper trading</title>"
    "<p>Paper trading backend. API documentation: <a href='/api/docs'>/api/docs</a>.</p>"
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def build_api_context(services: Services) -> ApiContext:
    guard = services.guard
    if guard is None:
        guard = GuardService(None, services.market, _now_ms)
    return ApiContext(
        services=services,
        guard=guard,
        list_runs=ListRuns(services.registry),
        compare=CompareRuns(services.registry),
        holdout=ValidateOnHoldout(services.market, services.backtests, services.registry, guard),
        reports=services.reports,
        bots=build_bot_service(services),
        sweeps=services.sweeps,
        replay=services.replay,
    )


def install_api(app: FastAPI, services: Services) -> None:
    app.state.api = build_api_context(services)
    app.add_exception_handler(DomainError, domain_error_handler)
    app.add_exception_handler(RequestValidationError, validation_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(Exception, unexpected_error_handler)
    for module in (
        guide,
        data,
        strategies,
        runs,
        settings,
        orders,
        wallet,
        markets,
        live,
        events,
        briefing,
        agents,
        compare,
        bots,
        sweeps,
        futures,
        algos,
        replay,
        margin,
    ):
        app.include_router(module.router, prefix=API_PREFIX)

    @app.get("/", include_in_schema=False, response_model=None)
    def root(request: Request, token: str | None = None) -> Response:
        if token is None:
            root = request.app.state.web_root
            return HTMLResponse(ROOT_TEXT) if root is None else index_response(root)
        expected = get_api(request).services.admin_token
        if not token_matches(token, expected):
            if request.app.state.web_root is None:
                return error_response(401, admin_required_info())
            # With the web app, a wrong link opens the app (no cookie) and the shell says why.
            return RedirectResponse("/?admin=invalid", status_code=303)
        response = RedirectResponse("/", status_code=303)
        set_admin_cookie(response, token)
        return response
