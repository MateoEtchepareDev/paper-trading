"""Host and origin checks (DNS rebinding and other websites), session tokens (F36) and the admin
token.

The host and origin guard is a pure ASGI middleware, so it wraps the whole app, including the
/mcp mount and streaming responses. No CORS headers are sent anywhere.

A host in `allowed_hosts` (for example host.docker.internal for an n8n container) is accepted only
with a session token. A session token is accepted on any host, but it reaches only /mcp, and over
MCP only the tools of SCOPE_TOOLS with its own agent_id.
"""

import hmac
import json
from collections.abc import Callable, Iterable
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from papertrading.adapters.inbound.rest.context import get_api
from papertrading.adapters.inbound.rest.errors import error_response
from papertrading.application.agent_tokens import SCOPE_TOOLS, TOKEN_PREFIX
from papertrading.domain.errors import DomainError, ErrorInfo

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
ADMIN_COOKIE = "pt_admin"
ADMIN_HINT = "open the link printed at startup, in the browser"
MCP_PATHS = ("/mcp", "/mcp/")
MCP_PROTOCOL_METHODS = frozenset({"initialize", "ping", "tools/list"})
TOKEN_HINT = "use the session token that the person issued for this agent session"

TokenResolver = Callable[[str], str | None]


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


def token_hosts(names: frozenset[str]) -> frozenset[str]:
    """The allowed names that are not loopback: they need a session token."""
    return names - frozenset(LOCAL_HOSTS)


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


def _bearer_of(headers: Headers) -> str | None:
    scheme, _, token = headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _denial(message: Any, agent_id: str) -> str | None:
    """Why one JSON-RPC message is refused for a session token, or None when it is allowed."""
    if not isinstance(message, dict):
        return "the body is not a JSON-RPC message"
    method: Any = message.get("method")
    if not isinstance(method, str):
        return "the message has no method"
    if method in MCP_PROTOCOL_METHODS or method.startswith("notifications/"):
        return None
    if method != "tools/call":
        return f"{method} is not allowed for a session token"
    params: Any = message.get("params")
    params = params if isinstance(params, dict) else {}
    name: Any = params.get("name")
    arguments: Any = params.get("arguments")
    arguments = arguments if isinstance(arguments, dict) else {}
    if name not in SCOPE_TOOLS:
        return f"tool {name} is not allowed for a session token"
    if arguments.get("agent_id") != agent_id:
        return "agent_id must be the id of this session"
    return None


async def _read_body(receive: Receive) -> bytes:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


class HostOriginGuard:
    def __init__(
        self,
        app: ASGIApp,
        names: frozenset[str],
        token_hosts: frozenset[str] = frozenset(),
        resolve_token: TokenResolver | None = None,
    ) -> None:
        self._app = app
        self._names = names
        self._token_hosts = token_hosts
        self._resolve = resolve_token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host = hostname_of(headers.get("host", ""))
        if host not in self._names:
            await self._reject(scope, receive, send, 421, "host_not_allowed", "Host not allowed.")
            return
        origin = headers.get("origin")
        if origin is not None and origin_host(origin) not in self._names:
            await self._reject(
                scope, receive, send, 403, "origin_not_allowed", "Origin not allowed."
            )
            return
        raw = _bearer_of(headers)
        token_request = raw is not None and raw.startswith(TOKEN_PREFIX)
        agent_id = self._resolve(raw) if token_request and raw and self._resolve else None
        if token_request and agent_id is None:
            await self._reject(scope, receive, send, 401, "token_invalid", "Token not valid.")
            return
        if agent_id is None and host in self._token_hosts:
            await self._reject(scope, receive, send, 401, "token_required", "Token required.")
            return
        if agent_id is None:
            await self._app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await self._reject(scope, receive, send, 403, "token_scope", "Not for a token.")
            return
        await self._scoped(scope, receive, send, agent_id)

    async def _scoped(self, scope: Scope, receive: Receive, send: Send, agent_id: str) -> None:
        if scope["path"] in MCP_PATHS and scope["method"] in ("GET", "DELETE"):
            # Streamable HTTP: a client asks GET for a server stream and DELETE to end its
            # session. 405 tells it the server offers neither, and it goes on with POST only;
            # a 403 reads as a failure and stalls some clients (n8n's MCP client).
            await self._reject(
                scope, receive, send, 405, "token_scope", "A session token only POSTs to MCP."
            )
            return
        if scope["path"] not in MCP_PATHS or scope["method"] != "POST":
            await self._reject(
                scope, receive, send, 403, "token_scope", "A session token only calls MCP tools."
            )
            return
        body = await _read_body(receive)
        try:
            parsed: Any = json.loads(body or b"null")
        except ValueError:
            await self._reject(scope, receive, send, 403, "token_scope", "The body is not JSON.")
            return
        messages: list[Any] = parsed if isinstance(parsed, list) else [parsed]
        reasons = [reason for m in messages if (reason := _denial(m, agent_id)) is not None]
        if reasons:
            await self._refuse(scope, receive, send, messages, reasons[0])
            return
        queued: list[Message] = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay() -> Message:
            return queued.pop() if queued else await receive()

        await self._app(scope, replay, send)

    async def _refuse(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        messages: list[Any],
        reason: str,
    ) -> None:
        text = (
            f"token_scope: {reason}. Use only get_briefing, get_agent, get_orders, "
            "place_order, cancel_order and log_decision, with this session's agent_id."
        )
        single = messages[0] if len(messages) == 1 else None
        if isinstance(single, dict) and single.get("method") == "tools/call":
            result = {
                "jsonrpc": "2.0",
                "id": single.get("id"),
                "result": {"content": [{"type": "text", "text": text}], "isError": True},
            }
            await JSONResponse(result)(scope, receive, send)
            return
        await self._reject(scope, receive, send, 403, "token_scope", text)

    async def _reject(
        self, scope: Scope, receive: Receive, send: Send, status: int, code: str, message: str
    ) -> None:
        info = ErrorInfo(
            code=code,
            message=message,
            hint=(
                TOKEN_HINT
                if code.startswith("token_")
                else "use http://127.0.0.1:<port> or localhost, or list the host in allowed_hosts"
            ),
        )
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = error_response(status, info)
        if status == 405:
            response.headers["allow"] = "POST"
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
