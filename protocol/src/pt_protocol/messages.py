"""Message types between the app and the sandbox, as frozen dataclasses."""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Any, ClassVar, Self


class UnknownMessage(ValueError):
    """A frame carries a `type` that no message class handles."""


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
    type: ClassVar[str] = "load"
    session_id: str
    code: str
    params: dict[str, Any]


@dataclass(frozen=True)
class Ready(BaseMessage):
    type: ClassVar[str] = "ready"
    session_id: str


@dataclass(frozen=True)
class Candle(BaseMessage):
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
    type: ClassVar[str] = "orders"
    orders: list[dict[str, Any]]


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
        raise UnknownMessage(f"unknown message type: {kind!r}")
    try:
        return cls.from_dict(data)  # type: ignore[return-value]
    except KeyError as exc:
        raise ValueError(f"{kind} is missing field {exc.args[0]}") from exc
