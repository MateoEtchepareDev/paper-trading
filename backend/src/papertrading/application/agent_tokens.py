"""Session-scoped MCP tokens for external drivers such as n8n (F36).

The person issues a token for one session (admin only). It is shown once and stored as a SHA-256
hash. The MCP gate (adapters/inbound/rest/security.py) lets it call only SCOPE_TOOLS, and only with
the session's own agent_id. A token stops working when its session stops, or when it is revoked.
"""

import hashlib
import secrets
from collections.abc import Callable
from typing import Protocol

from papertrading.application.ports import AgentRecord
from papertrading.domain.errors import DomainError, ErrorInfo

TOKEN_PREFIX = "ptk_"
SCOPE_TOOLS: frozenset[str] = frozenset(
    {"get_briefing", "get_agent", "get_orders", "place_order", "cancel_order", "log_decision"}
)
ACTIVE_STATUSES: frozenset[str] = frozenset({"starting", "running", "paused"})


class TokenStore(Protocol):
    def add_token(self, token_hash: str, agent_id: str, now: int) -> None: ...

    def revoke_tokens(self, agent_id: str, now: int) -> int: ...

    def token_agent(self, token_hash: str) -> str | None: ...


class SessionLookup(Protocol):
    def load(self, agent_id: str) -> AgentRecord | None: ...


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _not_found(agent_id: str) -> DomainError:
    return DomainError(
        ErrorInfo(
            code="agent_not_found",
            message=f"No agent session {agent_id}.",
            hint="list the sessions with get_agent",
            location="agent_id",
        )
    )


class AgentTokens:
    def __init__(
        self, store: TokenStore, sessions: SessionLookup, clock: Callable[[], int]
    ) -> None:
        self._store = store
        self._sessions = sessions
        self._clock = clock

    def issue(self, agent_id: str) -> str:
        """A new token for an active session. The raw token is returned here and nowhere else."""
        record = self._sessions.load(agent_id)
        if record is None:
            raise _not_found(agent_id)
        if record.state.status not in ACTIVE_STATUSES:
            raise DomainError(
                ErrorInfo(
                    code="agent_stopped",
                    message=f"{agent_id} is {record.state.status}.",
                    hint="start a new session",
                    location="agent_id",
                )
            )
        raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
        self._store.add_token(hash_token(raw), agent_id, self._clock())
        return raw

    def revoke(self, agent_id: str) -> int:
        if self._sessions.load(agent_id) is None:
            raise _not_found(agent_id)
        return self._store.revoke_tokens(agent_id, self._clock())

    def resolve(self, raw: str) -> str | None:
        """The session a presented token may act for, or None (unknown, revoked, or ended)."""
        if not raw.startswith(TOKEN_PREFIX):
            return None
        return self._store.token_agent(hash_token(raw))
