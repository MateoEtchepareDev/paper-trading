import json
from collections.abc import AsyncIterator, Mapping, Sequence
from decimal import Decimal
from pathlib import Path

from papertrading.application.ports import StreamEvent, StreamState, StreamStatus
from papertrading.domain.exchange.book import Level, OrderBook, PublicTrade
from papertrading.domain.models import Side


def encode_event(event: StreamEvent) -> dict[str, object]:
    if isinstance(event, OrderBook):
        return {
            "kind": "book",
            "symbol": event.symbol,
            "time": event.time,
            "bids": [[str(p), str(q)] for p, q in event.bids],
            "asks": [[str(p), str(q)] for p, q in event.asks],
        }
    if isinstance(event, PublicTrade):
        return {
            "kind": "trade",
            "symbol": event.symbol,
            "time": event.time,
            "price": str(event.price),
            "qty": str(event.qty),
            "taker_side": event.taker_side.value,
            "trade_id": event.trade_id,
        }
    return {
        "kind": "status",
        "symbol": event.symbol,
        "state": event.state.value,
        "time": event.time,
    }


def _levels(rows: object) -> tuple[Level, ...]:
    if not isinstance(rows, list):
        raise ValueError("book side must be a list of [price, qty] pairs")
    return tuple((Decimal(str(p)), Decimal(str(q))) for p, q in rows)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def decode_event(row: Mapping[str, object]) -> StreamEvent:
    kind = row["kind"]
    symbol = str(row["symbol"])
    time = int(str(row["time"]))
    if kind == "book":
        return OrderBook(symbol, time, _levels(row["bids"]), _levels(row["asks"]))
    if kind == "trade":
        return PublicTrade(
            symbol,
            time,
            Decimal(str(row["price"])),
            Decimal(str(row["qty"])),
            Side(str(row["taker_side"])),
            None if row.get("trade_id") is None else str(row["trade_id"]),
        )
    if kind == "status":
        return StreamStatus(symbol, StreamState(str(row["state"])), time)
    raise ValueError(f"unknown recording kind {kind!r}")


def read_recording(path: Path) -> list[StreamEvent]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [decode_event(json.loads(line)) for line in lines if line.strip()]


class ReplayStream:
    """A MarketStream that plays back a recorded event sequence once."""

    def __init__(self, events: Sequence[StreamEvent]) -> None:
        self._events = list(events)

    async def subscribe(self, symbol: str) -> None:
        return None

    async def unsubscribe(self, symbol: str) -> None:
        return None

    async def events(self) -> AsyncIterator[StreamEvent]:
        for event in self._events:
            yield event

    async def close(self) -> None:
        return None
