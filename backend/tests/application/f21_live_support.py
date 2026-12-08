"""F21 live test support: the preset bots started through BotService on the paper book, with the
real strategy SDK in-process (f21_support) and a scripted 1-minute path.

Candle i opens at BASE + i * STEP. A run started at NOW sees candle 599 as its last closed candle,
so its first candle is 600. `tick(i)` moves the clock to the poll of candle i (its close plus two
seconds), sends the book at that price (best bid = best ask = the close), and polls once.

Flat candles (open = high = low = close) with the book at the same price make the live book
matcher and the candle matcher agree, so the fills of a live run equal the backtest's on the same
path. The differences that remain are documented where the tests compare them."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from domain.fixtures import BTCUSDT

from application.f21_support import InProcessSandbox
from application.paper_support import ZERO_FEES, Clock, book_event, make_book
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.application.bots import BotService
from papertrading.application.live_control import LiveControl, RunView
from papertrading.application.paper_book import PaperBook
from papertrading.application.strategies import StrategyService
from papertrading.domain.errors import DomainError
from papertrading.domain.models import Candle

D = Decimal
STEP = 60_000
BASE = (1_700_000_000_000 // STEP) * STEP
NOW = BASE + 600 * STEP + 5_000
FIRST = 600


def at(index: int) -> int:
    return BASE + index * STEP


def closed_at(index: int) -> int:
    """The clock time at which candle `index` has closed and its poll runs."""
    return at(index + 1) + 2_000


def flat_candles(closes: Mapping[int, float]) -> list[Candle]:
    """One flat candle per index in `closes`, in index order."""
    return [Candle(t=at(i), o=p, h=p, l=p, c=p, v=1.0) for i, p in sorted(closes.items())]


def spot_path(prices: Sequence[float], first: int = FIRST) -> dict[int, float]:
    """Closes by candle index, starting at `first`."""
    return {first + k: p for k, p in enumerate(prices)}


class PathCandles:
    """The closed candles the live poll and the start read from."""

    def __init__(self, closes: Mapping[int, float]) -> None:
        self.closes = dict(closes)

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        found = [c for c in flat_candles(self.closes) if start <= c.t < end]
        return found


class FakeMarket:
    """The symbol rules BotService reads: BTCUSDT's base asset and lot step."""

    async def symbol_info(self, symbol: str) -> Any:
        return BTCUSDT

    async def dust(self, symbol: str) -> Decimal:
        return BTCUSDT.lot_size.step_size


@dataclass
class LiveBotRig:
    clock: Clock
    book: PaperBook
    control: LiveControl
    bots: BotService
    candles: PathCandles
    live_store: SqliteLiveStore
    db_dir: Path

    async def close(self) -> None:
        await self.control.close()
        await self.book.close()

    async def tick(self, index: int, price: str | None = None) -> None:
        """Send the book at candle `index`'s close, then poll: the live matcher sees the price."""
        self.clock.now = closed_at(index)
        close = str(self.candles.closes[index]) if price is None else price
        await self.book.live.handle(
            book_event(self.clock.now, [(close, "1000")], [(close, "1000")])
        )
        await self.control.poll_all()

    def spot(self, asset: str) -> Decimal:
        return self.book.wallets.spot.balance(asset).free

    def reserved_left(self, run_id: str) -> Decimal:
        return self.book.wallets.reserved(run_id).balance("USDT").free

    def is_released(self, run_id: str) -> bool:
        try:
            self.book.wallets.reserved(run_id)
        except DomainError:
            return True
        return False


async def _no_sleep(seconds: float) -> None:
    return None


def build_rig(db_dir: Path, closes: Mapping[int, float], now: int = NOW) -> LiveBotRig:
    """A paper book with 10,000 USDT, the real SDK, and the bots on the scripted closes."""
    clock = Clock(now)
    db = Database(db_dir / "db.sqlite")  # one connection for the paper book, runs and strategies
    book, _, _ = make_book(
        db_dir / "db.sqlite",
        clock,
        fees={"BTCUSDT": ZERO_FEES},
        initial={"USDT": D("10000")},
        db=db,
    )
    sandbox = InProcessSandbox()
    strategies = StrategyService(SqliteStrategyStore(db), sandbox, FakeMarket(), clock)  # type: ignore[arg-type]
    candles = PathCandles(closes)
    live_store = SqliteLiveStore(db)
    control = LiveControl(book, live_store, sandbox, candles, strategies, clock, 3, _no_sleep)  # type: ignore[arg-type]
    bots = BotService(strategies, None, control, FakeMarket())  # type: ignore[arg-type]
    return LiveBotRig(clock, book, control, bots, candles, live_store, db_dir)


def live_fills(view: RunView) -> list[tuple[str, float, float]]:
    """(side, price, qty) of every fill of a live run, in order, as fills_of gives them."""
    return [(str(f.side), float(f.price), float(f.qty)) for f in view.fills]
