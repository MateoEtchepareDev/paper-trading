"""F31 test support: an agent service on a fake clock, fake closed candles, the F14 book fake and a
store whose commit can be made to fail. Candle i opens at BASE + i * STEP; a session started at NOW
sees the candle before it as its last closed candle, so its first wake is candle 600."""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from application.paper_support import ZERO_FEES, Clock, book_event, make_book
from papertrading.adapters.outbound.storage.agent_store import SqliteAgentStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.application.agents import AgentService, StartRequest
from papertrading.application.live_control import LiveControl
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import AgentChange, AgentConfig, FeedEvent
from papertrading.domain.models import Candle

D = Decimal
STEP = 60_000
BASE = (1_700_000_000_000 // STEP) * STEP
NOW = BASE + 600 * STEP + 5_000
COUNT = 3_000
SYMBOL = "BTCUSDT"


def at(index: int) -> int:
    return BASE + index * STEP


def closed_at(index: int) -> int:
    """The clock time at which candle `index` has closed and its poll runs."""
    return at(index + 1) + 2_000


def index_at(time: int) -> int:
    """A candle index whose poll runs at or after `time`."""
    return (time - BASE) // STEP + 1


class FakeCandles:
    def __init__(self) -> None:
        self.prices: dict[int, float] = {}

    def set_price(self, index: int, price: float) -> None:
        self.prices[index] = price

    def candle(self, index: int) -> Candle:
        close = self.prices.get(index, 100.0)
        return Candle(t=at(index), o=close, h=close + 0.5, l=close - 0.5, c=close, v=1.0)

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        return [self.candle(i) for i in range(COUNT) if start <= at(i) < end]


class FailingAgentStore(SqliteAgentStore):
    """The agent store; the commit with number `fail_on` (1-based) raises instead."""

    def __init__(self, db: Database, fail_on: int | None = None) -> None:
        super().__init__(db)
        self.fail_on = fail_on
        self.commits = 0

    def _count(self) -> None:
        self.commits += 1
        if self.commits == self.fail_on:
            raise OSError("disk full (test)")

    def create(self, config: AgentConfig, change: AgentChange) -> None:
        self._count()
        super().create(config, change)

    def commit(self, change: AgentChange) -> None:
        self._count()
        super().commit(change)


class _NoSandbox:
    async def open(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no strategies in this test")


async def _no_sleep(seconds: float) -> None:
    # Yield to the loop so background pollers never spin without letting others run.
    await asyncio.sleep(0)


@dataclass
class Harness:
    clock: Clock
    db: Database
    paper: PaperBook
    agents: AgentService
    candles: FakeCandles
    store: FailingAgentStore
    live: LiveControl

    async def close(self) -> None:
        await self.agents.close()
        await self.live.close()
        await self.paper.close()

    async def tick(self, index: int, ask: str = "100", bid: str = "99.9") -> None:
        """Move to the poll of candle `index`, send a fresh book and poll every session. The
        closed candles near the poll take the book's ask as their close, so equity follows it."""
        for near in (index - 1, index):
            self.candles.set_price(near, float(ask))
        self.clock.now = closed_at(index)
        await self.paper.live.handle(book_event(self.clock.now, [(ask, "1000")], [(bid, "1000")]))
        await self.agents.poll_all()

    def spot(self, asset: str) -> Decimal:
        return self.paper.wallets.spot.balance(asset).free

    def feed(self) -> list[FeedEvent]:
        return SqliteFeedStore(self.db).after(0, None, None, 0, 10_000)

    def kinds(self) -> list[str]:
        return [e.kind for e in self.feed()]


async def build(
    db_dir: Path,
    fail_on: int | None = None,
    now: int = NOW,
    live_limit: int = 3,
    initial: Mapping[str, Decimal] | None = None,
) -> Harness:
    clock = Clock(now)
    db = Database(db_dir / "db.sqlite")
    book, _, _ = make_book(
        db_dir / "db.sqlite",
        clock,
        fees={SYMBOL: ZERO_FEES},
        initial=initial or {"USDT": D("1000")},
        db=db,
    )
    candles = FakeCandles()
    live = LiveControl(
        book,
        SqliteLiveStore(db),
        _NoSandbox(),  # pyright: ignore[reportArgumentType]
        candles,  # pyright: ignore[reportArgumentType]
        None,
        clock,
        live_limit,
        _no_sleep,
    )
    store = FailingAgentStore(db, fail_on)
    agents = AgentService(book, store, candles, clock, live, _no_sleep)  # pyright: ignore[reportArgumentType]
    return Harness(clock, db, book, agents, candles, store, live)


def request(
    quote: str = "200",
    symbols: Sequence[str] = (SYMBOL,),
    timeframe: str = "1m",
    **overrides: Any,
) -> StartRequest:
    values: dict[str, Any] = {
        "symbols": list(symbols),
        "quote": D(quote),
        "timeframe": timeframe,
        "by": "llm",
    }
    values.update(overrides)
    return StartRequest(**values)
