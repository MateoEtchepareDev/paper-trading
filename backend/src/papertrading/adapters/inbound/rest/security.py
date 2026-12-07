"""Host and origin checks (DNS rebinding and other websites) and the admin token.

The host and origin guard is a pure ASGI middleware, so it wraps the whole app, including the
/mcp mount and streaming responses. No CORS headers are sent anywhere.
"""

import hmac
from collections.abc import Iterable
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import Response
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from papertrading.adapters.inbound.rest.context import get_api
from papertrading.adapters.inbound.rest.errors import error_response
from papertrading.domain.errors import DomainError, ErrorInfo

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
ADMIN_COOKIE = "pt_admin"
ADMIN_HINT = "open the link printed at startup, in the browser"


def hostname_of(authority: str) -> str | None:
    """The lower-case host name of "host", "host:port", "[::1]:port" or an origin's netloc."""
    if not authority or "@" in authority or "/" in authority or "\\" in authority:
        return None
    try:
        parsed = urlsplit(f"//{authority}")
        _ = parsed.port
    except ValueError:
        return None
    return parsed.hostname or None


def allowed_names(extra: Iterable[str]) -> frozenset[str]:
    names = {name for name in LOCAL_HOSTS}
    for entry in extra:
        name = hostname_of(entry.strip())
        if name is not None:
            names.add(name)
    return frozenset(names)


def origin_host(origin: str) -> str | None:
    try:
        parsed = urlsplit(origin)
        if parsed.scheme not in ("http", "https"):
            return None
        _ = parsed.port
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return parsed.hostname or None


def mcp_transport_security(names: frozenset[str]) -> TransportSecuritySettings:
    """The MCP SDK's own DNS rebinding check, set to the same host list as ours."""
    hosts: list[str] = []
    origins: list[str] = []
    for name in sorted(names):
        authority = f"[{name}]" if ":" in name else name
        hosts.extend([authority, f"{authority}:*"])
        for scheme in ("http", "https"):
            origins.extend([f"{scheme}://{authority}", f"{scheme}://{authority}:*"])
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


class HostOriginGuard:
    def __init__(self, app: ASGIApp, names: frozenset[str]) -> None:
        self._app = app
        self._names = names

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if hostname_of(headers.get("host", "")) not in self._names:
            await self._reject(scope, receive, send, 421, "host_not_allowed", "Host not allowed.")
            return
        origin = headers.get("origin")
        if origin is not None and origin_host(origin) not in self._names:
            await self._reject(
                scope, receive, send, 403, "origin_not_allowed", "Origin not allowed."
            )
            return
        await self._app(scope, receive, send)

    async def _reject(
        self, scope: Scope, receive: Receive, send: Send, status: int, code: str, message: str
    ) -> None:
        info = ErrorInfo(
            code=code,
            message=message,
            hint="use http://127.0.0.1:<port> or localhost, or list the host in allowed_hosts",
        )
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = error_response(status, info)
        await response(scope, receive, send)


def token_matches(given: str | None, expected: str) -> bool:
    if not expected or not given:
        return False
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def bearer_token(request: Request) -> str | None:
    value = request.headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token.strip()


def cookie_token(request: Request) -> str | None:
    raw = request.headers.get("cookie")
    if not raw:
        return None
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:
        return None
    morsel = jar.get(ADMIN_COOKIE)
    return None if morsel is None else morsel.value


async def require_admin(request: Request) -> None:
    expected = get_api(request).services.admin_token
    if token_matches(bearer_token(request), expected) or token_matches(
        cookie_token(request), expected
    ):
        return
    raise DomainError(admin_required_info())


def is_admin_cookie(request: Request) -> bool:
    """True only for the browser cookie set from the startup link; the token is never read from a
    query string or header here."""
    return token_matches(cookie_token(request), get_api(request).services.admin_token)


def admin_required_info() -> ErrorInfo:
    return ErrorInfo(code="admin_required", message="This needs the admin token.", hint=ADMIN_HINT)


def set_admin_cookie(response: Response, token: str) -> None:
    response.set_cookie(ADMIN_COOKIE, token, httponly=True, samesite="strict", path="/")
