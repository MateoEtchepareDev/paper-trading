import asyncio
from decimal import Decimal
from pathlib import Path

from papertrading.adapters.outbound.market_data.replay_stream import read_recording
from papertrading.application.live_matching import LiveMatchingService
from papertrading.application.ports import StreamEvent, StreamState, StreamStatus
from papertrading.domain.exchange.account import Account
from papertrading.domain.exchange.book import OrderBook, PublicTrade
from papertrading.domain.exchange.book_matcher import BookSettings
from papertrading.domain.exchange.events import EventType
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import (
    LotSizeFilter,
    NotionalFilter,
    PriceFilter,
    SymbolInfo,
)
from papertrading.domain.exchange.wallet import Wallet
from papertrading.domain.models import Fill, OrderRequest, OrderStatus, OrderType, Side, TimeInForce

D = Decimal
BTCUSDT = SymbolInfo(
    symbol="BTCUSDT",
    base_asset="BTC",
    quote_asset="USDT",
    status="TRADING",
    base_precision=8,
    quote_precision=8,
    order_types=frozenset(OrderType),
    oco_allowed=True,
    oto_allowed=True,
    price_filter=PriceFilter(D("0.01"), D("1000000"), D("0.01")),
    lot_size=LotSizeFilter(D("0.00001"), D("9000"), D("0.00001")),
    market_lot_size=LotSizeFilter(D("0"), D("9000"), D("0")),
    notional=NotionalFilter(D("5"), True, D("9000000"), False, 5),
)
SYMBOLS: dict[str, SymbolInfo] = {"BTCUSDT": BTCUSDT}
RECORDING = Path(__file__).resolve().parents[1] / "fixtures" / "streams" / "btcusdt_60s.jsonl"


class FakeStream:
    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.unsubscribed: list[str] = []
        self.closed = False
        self.queue: asyncio.Queue[StreamEvent] = asyncio.Queue()

    async def subscribe(self, symbol: str) -> None:
        self.subscribed.append(symbol)

    async def unsubscribe(self, symbol: str) -> None:
        self.unsubscribed.append(symbol)

    async def events(self):  # type: ignore[no-untyped-def]
        while True:
            yield await self.queue.get()

    async def close(self) -> None:
        self.closed = True


class Clock:
    def __init__(self) -> None:
        self.now = 0

    def __call__(self) -> int:
        return self.now


def make(stream: FakeStream | None = None) -> tuple[LiveMatchingService, Account, Wallet, Clock]:
    wallet = Wallet({"USDT": D("100000"), "BTC": D("10")})
    account = Account(wallet, SYMBOLS, FeeSchedule(), owner_id="test")
    clock = Clock()
    service = LiveMatchingService(stream or FakeStream(), account, SYMBOLS, BookSettings(), clock)
    return service, account, wallet, clock


def book(t: int, asks: list[tuple[str, str]], bids: list[tuple[str, str]]) -> OrderBook:
    return OrderBook(
        "BTCUSDT",
        t,
        tuple((D(p), D(q)) for p, q in bids),
        tuple((D(p), D(q)) for p, q in asks),
    )


def buy_market(qty: str) -> OrderRequest:
    return OrderRequest(symbol="BTCUSDT", side=Side.BUY, type=OrderType.MARKET, quantity=D(qty))


def buy_limit(price: str, qty: str) -> OrderRequest:
    return OrderRequest(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT,
        quantity=D(qty),
        price=D(price),
        time_in_force=TimeInForce.GTC,
    )


async def test_nothing_is_subscribed_until_something_needs_it() -> None:
    stream = FakeStream()
    service, _, _, _ = make(stream)
    assert stream.subscribed == []
    assert service.status("BTCUSDT").state is StreamState.UNSUBSCRIBED
    await service.close()
    assert stream.closed


async def test_market_order_that_fills_at_once_releases_the_symbol() -> None:
    stream = FakeStream()
    service, _, _, clock = make(stream)
    clock.now = 1000
    await service.handle(book(1000, [("100", "1")], [("99", "1")]))
    order = await service.place(buy_market("0.5"))
    assert order.status is OrderStatus.FILLED
    assert stream.subscribed == ["BTCUSDT"]
    assert stream.unsubscribed == ["BTCUSDT"]
    assert service.status("BTCUSDT").state is StreamState.UNSUBSCRIBED
    await service.close()


async def test_resting_order_keeps_subscription_until_cancelled() -> None:
    stream = FakeStream()
    service, _, _, clock = make(stream)
    clock.now = 1000
    await service.handle(book(1000, [("100", "1")], [("98", "1")]))
    order = await service.place(buy_limit("99", "1"))
    assert stream.unsubscribed == []
    assert service.open_orders("BTCUSDT") == [order]
    canceled = await service.cancel(order.order_id)
    assert canceled.status is OrderStatus.CANCELED
    assert stream.unsubscribed == ["BTCUSDT"]
    await service.close()


async def test_watchers_hold_the_subscription_until_unwatched() -> None:
    stream = FakeStream()
    service, _, _, _ = make(stream)
    await service.watch("BTCUSDT")
    await service.watch("BTCUSDT")
    assert stream.subscribed == ["BTCUSDT"]
    await service.unwatch("BTCUSDT")
    assert stream.unsubscribed == []
    await service.unwatch("BTCUSDT")
    assert stream.unsubscribed == ["BTCUSDT"]
    await service.close()


async def test_status_follows_updates_staleness_and_reconnects() -> None:
    service, _, _, clock = make()
    await service.watch("BTCUSDT")
    clock.now = 1000
    await service.handle(book(1000, [("100", "1")], [("99", "1")]))
    assert service.status("BTCUSDT").state is StreamState.LIVE
    clock.now = 11_001
    assert service.status("BTCUSDT").state is StreamState.STALE
    await service.handle(StreamStatus("BTCUSDT", StreamState.RECONNECTING, 11_002))
    assert service.status("BTCUSDT").state is StreamState.RECONNECTING
    clock.now = 11_003
    await service.handle(book(11_003, [("100", "1")], [("99", "1")]))
    assert service.status("BTCUSDT").state is StreamState.LIVE
    await service.close()


async def test_market_order_on_a_stale_book_expires_on_tick_after_ten_seconds() -> None:
    service, account, _, clock = make()
    clock.now = 1000
    await service.handle(book(1000, [("100", "1")], [("99", "1")]))
    clock.now = 5000
    order = await service.place(buy_market("1"))
    assert order.status is OrderStatus.NEW
    clock.now = 14_999
    assert await service.tick() == []
    clock.now = 15_000
    assert await service.tick() == [order]
    assert order.status is OrderStatus.EXPIRED
    assert account.fills() == []
    notes = [e.type for e in service.drain_events()]
    assert EventType.NO_MARKET_DATA in notes
    await service.close()


async def test_run_consumes_the_stream_until_cancelled() -> None:
    stream = FakeStream()
    service, _, _, _ = make(stream)
    await service.watch("BTCUSDT")
    await stream.queue.put(book(1000, [("100", "1")], [("99", "1")]))
    for _ in range(100):
        if service.latest_book("BTCUSDT") is not None:
            break
        await asyncio.sleep(0.01)
    assert service.latest_book("BTCUSDT") is not None
    await service.close()


def _replay_scenario() -> list[StreamEvent]:
    return read_recording(RECORDING)


async def _replay(
    events: list[StreamEvent],
) -> tuple[list[Fill], dict[str, Decimal], dict[str, Decimal], list[EventType]]:
    service, account, wallet, clock = make()
    first_book = next(i for i, e in enumerate(events) if isinstance(e, OrderBook))
    lowest = min(e.price for e in events if isinstance(e, PublicTrade))
    for index, event in enumerate(events):
        clock.now = event.time
        if index == first_book:
            assert isinstance(event, OrderBook)
            await service.place(buy_market("0.01"))
            await service.place(buy_limit(str(event.bids[0][0]), "0.02"))
        if index == first_book + 1:
            await service.place(
                OrderRequest(
                    symbol="BTCUSDT",
                    side=Side.SELL,
                    type=OrderType.STOP_LOSS,
                    quantity=D("0.005"),
                    stop_price=lowest + D("0.01"),
                )
            )
        await service.handle(event)
    fills = account.fills()
    totals = {b.asset: b.total for b in wallet.balances()}
    locked = account.locked_by_asset()
    notes = [e.type for e in service.drain_events()]
    await service.close()
    return fills, totals, locked, notes


def _fill_key(fill: Fill) -> tuple[object, ...]:
    return (
        fill.order_id,
        str(fill.price),
        str(fill.qty),
        fill.is_maker,
        fill.time,
        str(fill.commission),
        fill.commission_asset,
    )


async def test_recorded_replay_is_deterministic_and_reconciles() -> None:
    events = _replay_scenario()
    fills, totals, locked, notes = await _replay(events)
    again, _, _, _ = await _replay(events)
    assert [_fill_key(f) for f in fills] == [_fill_key(f) for f in again]
    assert EventType.FILL_SKIPPED not in notes
    assert EventType.NO_MARKET_DATA not in notes
    assert {f.order_id for f in fills} == {1, 2, 3}
    assert {f.side for f in fills if f.order_id == 3} == {Side.SELL}

    base = D("10")
    quote = D("100000")
    for fill in fills:
        fee = fill.commission
        if fill.side is Side.BUY:
            base += fill.qty - (fee if fill.commission_asset == "BTC" else D("0"))
            quote -= fill.quote_qty
        else:
            base -= fill.qty
            quote += fill.quote_qty - (fee if fill.commission_asset == "USDT" else D("0"))
    assert totals["BTC"] == base
    assert totals["USDT"] == quote
    assert locked == {}
