"""Message types between the app and the sandbox, as frozen dataclasses."""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Any, ClassVar, Self

DEFAULT_LIMITS: dict[str, int] = {
    "candle_timeout_ms": 2000,
    "load_timeout_ms": 5000,
    "memory_mb": 512,
    "max_lookback": 500,
}


class UnknownMessage(ValueError):
    """A frame carries a `type` that no message class handles."""


def resolved_limits(limits: Mapping[str, Any]) -> dict[str, int]:
    return {key: int(limits.get(key, default)) for key, default in DEFAULT_LIMITS.items()}


@dataclass(frozen=True)
class BaseMessage:
    type: ClassVar[str]

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, **{f.name: getattr(self, f.name) for f in fields(self)}}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        return cls(**{f.name: data[f.name] for f in fields(cls)})


@dataclass(frozen=True)
class Load(BaseMessage):
    """Start a session. `code` is strategy source, or "builtin:<name>" for a built-in."""

    type: ClassVar[str] = "load"
    session_id: str
    code: str
    params: dict[str, Any] = field(default_factory=dict)
    symbol: dict[str, Any] = field(default_factory=dict)
    seed: int = 0
    limits: dict[str, Any] = field(default_factory=dict)
    warmup: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class Ready(BaseMessage):
    type: ClassVar[str] = "ready"
    session_id: str
    params: dict[str, Any] = field(default_factory=dict)
    warmup_needed: int = 0


@dataclass(frozen=True)
class Candle(BaseMessage):
    """One closed candle plus the portfolio view (position, cash, equity, open_orders, ...)."""

    type: ClassVar[str] = "candle"
    t: int
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    v: float
    portfolio: dict[str, Any]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Self:
        return cls(
            t=int(data["t"]),
            o=float(data["o"]),
            h=float(data["h"]),
            l=float(data["l"]),
            c=float(data["c"]),
            v=float(data["v"]),
            portfolio=dict(data["portfolio"]),
        )


@dataclass(frozen=True)
class Orders(BaseMessage):
    """Intents (F06 format, or {"cancel": order_id}) and the log lines for one candle."""

    type: ClassVar[str] = "orders"
    intents: list[dict[str, Any]]
    logs: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ErrorMessage(BaseMessage):
    type: ClassVar[str] = "error"
    code: str
    message: str
    line: int | None = None
    hint: str | None = None


@dataclass(frozen=True)
class Close(BaseMessage):
    type: ClassVar[str] = "close"


type AnyMessage = Load | Ready | Candle | Orders | ErrorMessage | Close

_REGISTRY: dict[str, type[BaseMessage]] = {
    cls.type: cls for cls in (Load, Ready, Candle, Orders, ErrorMessage, Close)
}


def decode(data: Mapping[str, Any]) -> AnyMessage:
    kind = data.get("type")
    cls = _REGISTRY.get(kind) if isinstance(kind, str) else None
    if cls is None:
        raise UnknownMessage(f"unknown message type {kind!r}")
    try:
        return cls.from_dict(data)  # type: ignore[return-value]
    except KeyError as exc:
        raise ValueError(f"{kind} is missing field {exc.args[0]}") from exc
