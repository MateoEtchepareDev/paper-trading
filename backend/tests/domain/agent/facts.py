"""Builders for the briefing inputs (F30 tests): one BTCUSDT snapshot from seeded candles."""

from decimal import Decimal

from domain.agent.synthetic import candles
from papertrading.domain.agent.briefing import (
    AccountFacts,
    BalanceFact,
    OrderFact,
    PositionFact,
    Stats24h,
    SymbolFacts,
)
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.models import Side

D = Decimal
MIN_MS = 60_000
TIMEFRAME_STEP = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
NOW = 1_700_000_000_000 + 400 * 900_000


def book(mid: str = "61842.10", levels: int = 20, big: str | None = None) -> OrderBook:
    bids = []
    asks = []
    for i in range(levels):
        bids.append((D(mid) - D("0.01") * (i + 1) * 5, D("1.0") + D(i) / D(10)))
        asks.append((D(mid) + D("0.01") * (i + 1) * 5, D("1.0") + D(i) / D(10)))
    if big is not None:
        asks[3] = (asks[3][0], D(big))
    return OrderBook("BTCUSDT", NOW, tuple(bids), tuple(asks))


def trades(count: int = 6) -> tuple[PublicTrade, ...]:
    out = []
    for i in range(count):
        side = Side.BUY if i % 3 else Side.SELL
        out.append(
            PublicTrade(
                "BTCUSDT", NOW - (count - i) * 20_000, D("61842.10"), D("0.5"), side, str(i)
            )
        )
    return tuple(out)


def symbol(
    *,
    with_book: bool = True,
    big: str | None = None,
    orders: tuple[OrderFact, ...] = (),
    position: PositionFact | None = None,
    stats: bool = True,
) -> SymbolFacts:
    frames = {
        "15m": tuple(candles(200, 30, TIMEFRAME_STEP["15m"])),
        "1h": tuple(candles(200, 31, TIMEFRAME_STEP["1h"])),
        "4h": tuple(candles(60, 32, TIMEFRAME_STEP["4h"])),
        "1d": tuple(candles(10, 33, TIMEFRAME_STEP["1d"])),
    }
    return SymbolFacts(
        symbol="BTCUSDT",
        base="BTC",
        quote="USDT",
        tick=D("0.01"),
        step=D("0.00001"),
        wake="15m",
        candles=frames,
        last_price=D("61842.10"),
        stats=Stats24h(
            last=D("61842.10"),
            change_pct=D("2.31"),
            high=D("62300"),
            low=D("60110"),
            quote_volume=D("1920000000"),
        )
        if stats
        else None,
        book=book(big=big) if with_book else None,
        trades=trades(),
        position=position,
        orders=orders,
    )


def account() -> AccountFacts:
    return AccountFacts(
        balances=(
            BalanceFact("BTC", D("0.0095"), D("0"), D("587.5")),
            BalanceFact("USDT", D("412.3"), D("0"), D("412.3")),
        ),
        equity=D("999.8"),
    )


def order(order_id: int = 7) -> OrderFact:
    return OrderFact(order_id, Side.SELL, "STOP_LOSS", D("0.0095"), None, D("60900"))


def held() -> PositionFact:
    return PositionFact("BTC", D("0.0095"), D("61700"), D("1.35"))
