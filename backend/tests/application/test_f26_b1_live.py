"""F26 B1 live: a TWAP on the spot book (paper harness), with a restart mid-order.

Hand numbers: the book is 99 / 101 with 10 BTC on each side, so each market child fills at 101
and the average price is 101. The TWAP is 0.5 BTC over 600 s: one slot of 0.05 a minute.
- Place at 0 s: slot 1 (0.05). Ticks at 1, 2, 3 and 4 minutes fill slots 2 to 5 (0.05 each).
- Restart at 4 min 30 s: the executed quantity is still 0.25 (five fills), and nothing goes out
  until the next minute.
- At 5 min the slot 6 goes out for 0.30 - 0.25 = 0.05. The average price stays 101.
- Cancel at 5 min 30 s: CANCELLED with 0.30 kept (six fills); no child goes out after it.
"""

from decimal import Decimal
from pathlib import Path

from application.paper_support import Clock, book_event
from application.test_f15_paper import started
from papertrading.adapters.outbound.storage.algo_store import SqliteAlgoStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.application.algo_orders import AlgoService, Venues
from papertrading.application.algo_venues import SpotAlgoVenue
from papertrading.application.paper_book import PaperBook
from papertrading.domain.algo import AlgoKind, AlgoRequest, AlgoStatus
from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.models import OrderSource, Side

D = Decimal
MIN = 60_000
START = 1_000


def request() -> AlgoRequest:
    return AlgoRequest("BTCUSDT", Side.BUY, AlgoKind.TWAP, D("0.5"), 600)


async def quote(book: PaperBook, t: int) -> None:
    """The live matcher works on stream events: a market child fills on the next one."""
    await book.live.handle(book_event(t, asks=[("101", "10")], bids=[("99", "10")]))


async def test_spot_twap_resumes_after_a_restart_and_keeps_the_executed_quantity(
    tmp_path: Path,
) -> None:
    clock = Clock(START)
    book, _, _, _, _ = await started(tmp_path / "db.sqlite", clock)
    await quote(book, START)
    store = SqliteAlgoStore(Database(tmp_path / "algo.sqlite"))
    service = AlgoService(store, Venues(spot=SpotAlgoVenue(book)), clock)

    state = await service.place(request())
    assert state.algo_id == 1
    for minute in range(1, 5):
        clock.now = START + minute * MIN
        await quote(book, clock.now)
        await service.tick()
    assert service.get(1).executed == D("0.20")
    assert len(service.get(1).children) == 5

    # The process restarts at 4 min 30 s: a new service reads the saved state.
    clock.now = START + 4 * MIN + 30_000
    await quote(book, clock.now)
    restarted = AlgoService(store, Venues(spot=SpotAlgoVenue(book)), clock)
    await restarted.tick()
    resumed = restarted.get(1)
    assert resumed.executed == D("0.25")
    assert len(resumed.children) == 5

    clock.now = START + 5 * MIN
    await quote(book, clock.now)
    await restarted.tick()
    assert restarted.get(1).executed == D("0.25")
    assert len(restarted.get(1).children) == 6
    child = book.account.order(restarted.get(1).children[-1])
    assert child.source is OrderSource.ALGO and child.source_id == "1"
    assert child.orig_qty == D("0.05")

    clock.now = START + 5 * MIN + 30_000
    await quote(book, clock.now)
    await restarted.tick()
    assert restarted.get(1).executed == D("0.30")
    cancelled = await restarted.cancel(1)
    assert cancelled.status is AlgoStatus.CANCELLED
    assert cancelled.executed == D("0.30")
    assert cancelled.average_price == D("101")
    await book.close()


async def test_cancel_stops_the_order_and_a_second_cancel_is_refused(tmp_path: Path) -> None:
    clock = Clock(START)
    book, _, _, _, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(START, asks=[("101", "10")], bids=[("99", "10")]))
    service = AlgoService(
        SqliteAlgoStore(Database(tmp_path / "algo.sqlite")),
        Venues(spot=SpotAlgoVenue(book)),
        clock,
    )
    await service.place(request())
    cancelled = await service.cancel(1)
    assert cancelled.status is AlgoStatus.CANCELLED
    clock.now = START + 2 * MIN
    await service.tick()
    assert len(service.get(1).children) == 1
    try:
        await service.cancel(1)
    except DomainError as exc:
        assert exc.info.code == ErrorCode.ORDER_NOT_OPEN
    else:  # pragma: no cover - the second cancel must be refused
        raise AssertionError("a second cancel was accepted")
    await book.close()


async def test_a_refused_order_places_nothing_and_releases_its_book(tmp_path: Path) -> None:
    # 0.00002 BTC over 600 s is 0.000002 a minute, under minQty: refused, nothing saved.
    clock = Clock(START)
    book, _, _, _, _ = await started(tmp_path / "db.sqlite", clock)
    await book.live.handle(book_event(START, asks=[("101", "10")], bids=[("99", "10")]))
    service = AlgoService(
        SqliteAlgoStore(Database(tmp_path / "algo.sqlite")),
        Venues(spot=SpotAlgoVenue(book)),
        clock,
    )
    try:
        await service.place(AlgoRequest("BTCUSDT", Side.BUY, AlgoKind.TWAP, D("0.00002"), 600))
    except DomainError as exc:
        assert exc.info.code == ErrorCode.ALGO_LIMIT
    else:  # pragma: no cover - a refused order must not be accepted
        raise AssertionError("the order under minQty was accepted")
    assert service.states() == []
    await book.close()
