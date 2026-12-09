"""JSON codec for the futures journal: money as strings, enums and order requests tagged so
they come back as the same types. Pure."""

from collections.abc import Mapping, Sequence
from dataclasses import fields
from decimal import Decimal
from enum import Enum
from typing import Any, cast

from papertrading.domain.exchange.futures import MarginMode, PositionMode, PositionSide
from papertrading.domain.models import OrderRequest, OrderSource, OrderType, Side, TimeInForce

_ENUMS: dict[str, type[Enum]] = {
    cls.__name__: cls
    for cls in (
        Side,
        OrderType,
        TimeInForce,
        OrderSource,
        PositionSide,
        MarginMode,
        PositionMode,
    )
}
_REQUEST = "order_request"


def encode(value: object) -> Any:
    if isinstance(value, Enum):
        return {"enum": type(value).__name__, "value": value.value}
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, Decimal):
        return {"dec": str(value)}
    if isinstance(value, OrderRequest):
        return {_REQUEST: {f.name: encode(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, Mapping):
        mapping = cast(Mapping[str, object], value)
        return {str(key): encode(item) for key, item in mapping.items()}
    if isinstance(value, Sequence) and not isinstance(value, str):
        items = cast(Sequence[object], value)
        return [encode(item) for item in items]
    raise TypeError(f"the journal cannot store {type(value).__name__}")


def decode(value: Any) -> Any:
    if isinstance(value, list):
        items = cast(list[Any], value)
        return [decode(item) for item in items]
    if not isinstance(value, dict):
        return value
    raw = cast(dict[str, Any], value)
    if "enum" in raw:
        return _ENUMS[str(raw["enum"])](raw["value"])
    if "dec" in raw:
        return Decimal(str(raw["dec"]))
    if _REQUEST in raw:
        parts = cast(dict[str, Any], raw[_REQUEST])
        return OrderRequest(**{name: decode(item) for name, item in parts.items()})
    return {key: decode(item) for key, item in raw.items()}
