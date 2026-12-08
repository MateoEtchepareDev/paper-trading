"""F21 test support: a Rebalancing session on a fake clock, with three coins, hourly candles and
a fake order book per coin. Candle k opens at BASE + k * HOUR and its poll runs at closed_at(k).
A session started at NOW sees candle 9 as its last closed candle, so its first wake is candle 10.

The wake runs through AgentRunner._rebalance_wake (no model), driven by a fake driver that
starts the runner's drain on each wake-up, as the app does."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from domain.fixtures import BTCUSDT

from application.paper_support import Clock, FailingStore, QueueStream
from papertrading.adapters.outbound.storage.agent_store import SqliteAgentStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.agent_runner import AgentRunner
from papertrading.application.agents import AgentService, StartRequest
from papertrading.application.live_control import LiveControl
from papertrading.application.paper_book import PaperBook
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import LotSizeFilter, SymbolInfo
from papertrading.domain.models import Candle

D = Decimal
HOUR = 3_600_000
BASE = 1_700_000_000_000 // HOUR * HOUR
NOW = BASE + 10 * HOUR + 5_000
ZERO_FEES = FeeSchedule(maker=D(0), taker=D(0))
ETHUSDT = replace(BTCUSDT, symbol="ETHUSDT", base_asset="ETH", quote_asset="USDT")
BNBUSDT = replace(
    BTCUSDT,
    symbol="BNBUSDT",
    base_asset="BNB",
    quote_asset="USDT",
    lot_size=LotSizeFilter(min_qty=D("0.001"), max_qty=D("100000"), step_size=D("0.001")),
)
INFOS: dict[str, SymbolInfo] = {"BTCUSDT": BTCUSDT, "ETHUSDT": ETHUSDT, "BNBUSDT": BNBUSDT}
COINS = ("BTC", "ETH", "BNB")


def closed_at(index: int) -> int:
    """The clock time at which hourly candle `index` has closed and its poll runs."""
    return BASE + (index + 1) * HOUR + 2_000


class ScriptedCandles:
    """Hourly closes per symbol: index k is the close of candle k."""

    def __init__(self) -> None:
        self.closes: dict[str, dict[int, float]] = {s: {} for s in INFOS}

    def script(self, index: int, btc: str, eth: str, bnb: str) -> None:
        for symbol, close in zip(INFOS, (btc, eth, bnb), strict=True):
            self.closes[symbol][index] = float(close)

    def price(self, symbol: str, index: int) -> Decimal:
        return D(str(self.closes[symbol][index]))

    async def fetch_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        if timeframe != "1h":
            raise AssertionError("the rebalance test scripts 1h candles only")
        out: list[Candle] = []
        for index, close in sorted(self.closes[symbol].items()):
            t = BASE + index * HOUR
            if start <= t < end:
                out.append(Candle(t=t, o=close, h=close, l=close, c=close, v=1.0))
        return out


class FakeDriver:
    """Starts the runner's drain on each wake-up, as the app's driver does."""

    def __init__(self, runner: "AgentRunner") -> None:
        self.runner = runner

    def wakeup(self, agent_id: str) -> None:
        self.runner.wakeup(agent_id)

    def usable(self) -> bool:
        return False

    def require(self) -> None:
        return None


class FailingAgentStore(SqliteAgentStore):
    pass


async def _no_sleep(seconds: float) -> None:
    await asyncio.sleep(0)


@dataclass
class Rig:
    clock: Clock
    book: PaperBook
    agents: AgentService
    candles: ScriptedCandles
    live: LiveControl
    runner: AgentRunner
    store: SqliteAgentStore

    async def close(self) -> None:
        await self.agents.close()
        await self.live.close()
        await self.book.close()

    async def tick(self, index: int) -> None:
        """Send each coin's book at its scripted close, then poll; wait for the wake to finish."""
        self.clock.now = closed_at(index)
        for symbol in INFOS:
            price = self.candles.price(symbol, index)
            book = OrderBook(
                symbol,
                self.clock.now,
                ((price, D(1000)),),
                ((price, D(1000)),),
            )
            await self.book.live.handle(book)
        await self.agents.poll_all()
        await self.runner.settle()

    def spot(self, asset: str) -> Decimal:
        return self.book.wallets.spot.balance(asset).free


def build(db_dir: Path) -> Rig:
    clock = Clock(NOW)
    db = Database(db_dir / "db.sqlite")
    feed = QueueStream()
    store = FailingStore(SqliteTradingStore(db), None)
    fees = {s: ZERO_FEES for s in INFOS}

    async def catalog() -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule]]:
        return dict(INFOS), dict(fees)

    book = PaperBook(store, lambda: feed, catalog, clock, {"USDT": D("1000")})
    candles = ScriptedCandles()
    live = LiveControl(
        book,
        SqliteLiveStore(db),
        _NoSandbox(),  # pyright: ignore[reportArgumentType]
        candles,  # pyright: ignore[reportArgumentType]
        None,
        clock,
        3,
        _no_sleep,
    )
    agent_store = FailingAgentStore(db)
    agents = AgentService(
        book,
        agent_store,  # pyright: ignore[reportArgumentType]
        candles,  # pyright: ignore[reportArgumentType]
        clock,
        live,
        _no_sleep,
    )
    runner = AgentRunner(
        agents,
        None,  # pyright: ignore[reportArgumentType]
        None,  # pyright: ignore[reportArgumentType]
        agent_store,
        None,  # pyright: ignore[reportArgumentType]
        clock,
        "",
    )
    agents.attach_driver(runner)  # pyright: ignore[reportArgumentType]
    return Rig(clock, book, agents, candles, live, runner, agent_store)


class _NoSandbox:
    async def open(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no strategies in this test")


def setup_request(
    investment: str = "1000",
    threshold: str = "2",
    trigger: str = "threshold",
    interval: str = "1d",
    stop_loss: str | None = None,
    take_profit: str | None = None,
    sell_all: bool = False,
    targets: Sequence[tuple[str, str]] = (("BTC", "50"), ("ETH", "30"), ("BNB", "20")),
) -> StartRequest:
    settings: dict[str, Any] = {
        "quote": "USDT",
        "investment": investment,
        "coins": [{"coin": c, "allocation": a} for c, a in targets],
        "trigger_type": trigger,
        "threshold": threshold,
        "interval": interval,
        "sell_all_on_stop": sell_all,
    }
    if stop_loss is not None:
        settings["stop_loss"] = stop_loss
    if take_profit is not None:
        settings["take_profit"] = take_profit
    return StartRequest(
        symbols=[f"{c}USDT" for c, _ in targets],
        quote=D(investment),
        by="person",
        driver="bot.rebalance",
        rebalance=settings,
    )


__all__ = [
    "BASE",
    "COINS",
    "HOUR",
    "INFOS",
    "NOW",
    "Rig",
    "ScriptedCandles",
    "build",
    "closed_at",
    "setup_request",
]
