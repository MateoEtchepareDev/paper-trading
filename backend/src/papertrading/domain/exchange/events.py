from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class EventType(StrEnum):
    ORDER_NEW = "ORDER_NEW"
    ORDER_FILLED = "ORDER_FILLED"
    ORDER_PARTIALLY_FILLED = "ORDER_PARTIALLY_FILLED"
    ORDER_CANCELED = "ORDER_CANCELED"
    ORDER_EXPIRED = "ORDER_EXPIRED"
    ORDER_REJECTED = "ORDER_REJECTED"
    TRADE = "TRADE"
    BALANCE = "BALANCE"
    BOOK_DEPTH_EXCEEDED = "BOOK_DEPTH_EXCEEDED"
    NO_MARKET_DATA = "NO_MARKET_DATA"
    FILL_SKIPPED = "FILL_SKIPPED"


@dataclass(frozen=True, slots=True)
class Event:
    type: EventType
    time: int
    order_id: int | None
    data: Mapping[str, str]
