from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from papertrading.domain.models import Side

Level = tuple[Decimal, Decimal]

MAX_BOOK_LEVELS = 20
_ZERO = Decimal("0")


def _check_levels(name: str, levels: tuple[Level, ...]) -> None:
    if len(levels) > MAX_BOOK_LEVELS:
        raise ValueError(f"{name} has {len(levels)} levels; the maximum is {MAX_BOOK_LEVELS}")
    for price, qty in levels:
        if price <= _ZERO or qty <= _ZERO:
            raise ValueError(f"{name} level {price} x {qty} must have positive price and quantity")


@dataclass(frozen=True, slots=True)
class OrderBook:
    symbol: str
    time: int
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]

    def __post_init__(self) -> None:
        _check_levels("bids", self.bids)
        _check_levels("asks", self.asks)

    def best_bid(self) -> Decimal | None:
        return self.bids[0][0] if self.bids else None

    def best_ask(self) -> Decimal | None:
        return self.asks[0][0] if self.asks else None


@dataclass(frozen=True, slots=True)
class PublicTrade:
    symbol: str
    time: int
    price: Decimal
    qty: Decimal
    taker_side: Side
    trade_id: str | None = None

    def __post_init__(self) -> None:
        if self.price <= _ZERO or self.qty <= _ZERO:
            raise ValueError("trade price and quantity must be positive")


def opposite_levels(book: OrderBook, side: Side) -> tuple[Level, ...]:
    """The levels a taker on `side` consumes: asks for a buy, bids for a sell."""
    return book.asks if side is Side.BUY else book.bids


def through(side: Side, market: Decimal, limit: Decimal) -> bool:
    """True when `market` is strictly better than `limit` for `side` (touch does not count)."""
    return market < limit if side is Side.BUY else market > limit


def within(side: Side, market: Decimal, limit: Decimal) -> bool:
    """True when `market` is at or better than `limit` for `side` (a taker may trade there)."""
    return market <= limit if side is Side.BUY else market >= limit


def total_qty(levels: Iterable[Level]) -> Decimal:
    return sum((qty for _, qty in levels), _ZERO)
