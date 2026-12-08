"""F21 AC5, money: a grid, a DCA, a Rebalancing session, an agent session and a manual spot trade
run at once on shared symbols. Then every run is stopped, and every wallet and the ledger must
reconcile to the cent.

One paper book, one clock, hourly candles and the real SDK in-process. The scripted closes:
- BTCUSDT: the grid's path of test_f21_live (100 at candle 599; 100, 100, 100, 96, 94, 91, 89, 92,
  96, 101, 106, 111, 107 for candles 600 to 612);
- ETHUSDT: the DCA's path (100 at 599; 100, 100, 89, 69, 85, then 85);
- BNBUSDT: 300 until candle 607, then 330 (the manual trade).

Each run has its own wallet; the book prices are the only thing the runs share, and each run's
fills are the ones it makes alone. Zero fees throughout.

Hand totals, from 30,000 USDT in the spot wallet:
- grid (400 reserved): buys 2.0 BTC at 100, 1.05263 at 95 and 1.11111 at 90 (399.99975 quote),
  sells 1.11111 at 95, 1.05263 at 100, 1.0 at 105 and 1.0 at 110 (425.81845): +25.8187;
- DCA (1,000 reserved): round 1 buys 1.0 at 100, 1.0 at 90 and 2.57142 at 70 (369.9994) and sells
  4.57142 at 84.99 (388.5249858); round 2 buys 1.17647 at 85 (99.99995) and the stop sells the same
  back: +18.5255858;
- manual BNB: 2 bought at 300 and 2 sold at 330: +60;
- agent session (500 reserved): 1 BTC bought at 96 and sold at 106: +10.
- rebalance (1,000 reserved, BTC/ETH/BNB): its fills are summed from its account, so its share is
  checked by the reconciliation rather than copied from the simulator.
"""

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

from application.f21_rebalance_support import BASE, HOUR, INFOS, ScriptedCandles
from application.f21_support import InProcessSandbox
from application.paper_support import ZERO_FEES, Clock, FailingStore, QueueStream
from papertrading.adapters.outbound.storage.agent_store import SqliteAgentStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.agent_runner import AgentRunner
from papertrading.application.agents import AgentService
from papertrading.application.agents import StartRequest as AgentStartRequest
from papertrading.application.bots import BotService
from papertrading.application.live_control import LiveControl
from papertrading.application.paper_book import PaperBook
from papertrading.application.strategies import StrategyService
from papertrading.bots.params import DCA, GRID
from papertrading.domain.agent.session import DRIVER_EXTERNAL
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import OrderRequest, OrderType, Side

D = Decimal
FIRST = 600
NOW = BASE + FIRST * HOUR + 5_000
GRID_RAW = {"investment": 400, "lower_price": 90, "upper_price": 110, "grids": 4}
DCA_RAW = {
    "base_order": 100,
    "dca_order": 90,
    "price_deviation": 10,
    "max_dca_orders": 2,
    "deviation_multiplier": 2,
    "dca_size_multiplier": 2,
    "take_profit": 5,
    "cooldown_s": 0,
}
REBALANCE_RAW = {
    "investment": "1000",
    "coins": [
        {"coin": "BTC", "allocation": "50"},
        {"coin": "ETH", "allocation": "30"},
        {"coin": "BNB", "allocation": "20"},
    ],
    "trigger_type": "threshold",
    "threshold": "2",
    "sell_all_on_stop": True,
}
BTC_PATH = [100.0, 100.0, 100.0, 96.0, 94.0, 91.0, 89.0, 92.0, 96.0, 101.0, 106.0, 111.0, 107.0]
ETH_PATH = [100.0, 100.0, 89.0, 69.0, 85.0, 85.0, 85.0, 85.0, 85.0, 85.0, 85.0, 85.0, 85.0]
BNB_PATH = [300.0] * 8 + [330.0] * 5
CLOSED_BEFORE = {"BTCUSDT": 100.0, "ETHUSDT": 100.0, "BNBUSDT": 300.0}


def closed_at(index: int) -> int:
    """The clock time at which hourly candle `index` has closed and its poll runs."""
    return BASE + (index + 1) * HOUR + 2_000


class FakeMarket:
    """The symbol rules of the three coins; BotService reads the base asset and the lot step."""

    async def symbol_info(self, symbol: str) -> SymbolInfo:
        return INFOS[symbol]

    async def dust(self, symbol: str) -> Decimal:
        return INFOS[symbol].lot_size.step_size


async def _no_sleep(seconds: float) -> None:
    await asyncio.sleep(0)


class LedgerRig:
    def __init__(
        self,
        clock: Clock,
        book: PaperBook,
        candles: ScriptedCandles,
        live: LiveControl,
        agents: AgentService,
        runner: AgentRunner,
        bots: BotService,
    ) -> None:
        self.clock = clock
        self.book = book
        self.candles = candles
        self.live = live
        self.agents = agents
        self.runner = runner
        self.bots = bots

    async def close(self) -> None:
        await self.agents.close()
        await self.live.close()
        await self.book.close()

    async def tick(self, index: int) -> None:
        """Send each coin's book at its close, then poll every run and session once."""
        self.clock.now = closed_at(index)
        for symbol in INFOS:
            price = D(str(self.candles.closes[symbol][index]))
            await self.book.live.handle(
                OrderBook(symbol, self.clock.now, ((price, D(1000)),), ((price, D(1000)),))
            )
        await self.live.poll_all()
        await self.agents.poll_all()
        await self.runner.settle()


async def build(db_dir: Path, candles: ScriptedCandles) -> LedgerRig:
    clock = Clock(NOW)
    db = Database(db_dir / "db.sqlite")
    feed = QueueStream()
    store = FailingStore(SqliteTradingStore(db), None)
    fees = {s: ZERO_FEES for s in INFOS}

    async def catalog() -> tuple[dict[str, SymbolInfo], dict[str, Any]]:
        return dict(INFOS), dict(fees)

    book = PaperBook(store, lambda: feed, catalog, clock, {"USDT": D("30000")})  # type: ignore[arg-type]
    sandbox = InProcessSandbox()
    market = FakeMarket()
    strategies = StrategyService(SqliteStrategyStore(db), sandbox, market, clock)  # type: ignore[arg-type]
    live = LiveControl(book, SqliteLiveStore(db), sandbox, candles, strategies, clock, 5, _no_sleep)  # type: ignore[arg-type]
    agent_store = SqliteAgentStore(db)
    agents = AgentService(book, agent_store, candles, clock, live, _no_sleep)  # type: ignore[arg-type]
    runner = AgentRunner(agents, None, None, agent_store, None, clock, "")  # type: ignore[arg-type]
    agents.attach_driver(runner)  # type: ignore[arg-type]
    bots = BotService(strategies, None, live, market, agents)  # type: ignore[arg-type]
    return LedgerRig(clock, book, candles, live, agents, runner, bots)


def scripted() -> ScriptedCandles:
    candles = ScriptedCandles()
    paths = {"BTCUSDT": BTC_PATH, "ETHUSDT": ETH_PATH, "BNBUSDT": BNB_PATH}
    for symbol, path in paths.items():
        candles.closes[symbol][FIRST - 1] = CLOSED_BEFORE[symbol]
        for offset, close in enumerate(path):
            candles.closes[symbol][FIRST + offset] = close
    return candles


MANUAL_BUY_AT, MANUAL_SELL_AT = 602, 608  # BNB 300, then 330
AGENT_BUY_AT, AGENT_SELL_AT = 603, 610  # BTC 96, then 106


def _market(symbol: str, side: Side, quantity: Decimal) -> OrderRequest:
    return OrderRequest(symbol=symbol, side=side, type=OrderType.MARKET, quantity=quantity)


async def manual_steps(rig: LedgerRig, index: int, agent: str) -> None:
    """The person's spot trade and the agent session's manual orders, after a candle's poll."""
    if index == MANUAL_BUY_AT:
        await rig.book.live.place(_market("BNBUSDT", Side.BUY, D(2)))
    if index == AGENT_BUY_AT:
        await rig.agents.place(agent, _market("BTCUSDT", Side.BUY, D(1)))
    if index == MANUAL_SELL_AT:
        await rig.book.live.place(_market("BNBUSDT", Side.SELL, D(2)))
    if index == AGENT_SELL_AT:
        await rig.agents.place(agent, _market("BTCUSDT", Side.SELL, D(1)))


def ledger_matches_balances(rig: LedgerRig) -> None:
    """Every wallet and asset: the sum of its ledger rows is its balance, to the last digit."""
    moved: dict[tuple[str, str], Decimal] = {}
    for row in rig.book.ledger(None, 100_000, 0):
        key = (row.wallet, row.asset)
        moved[key] = moved.get(key, D(0)) + row.free_delta + row.locked_delta
    held = {(b.wallet, b.asset): b.free + b.locked for b in rig.book.balances()}
    for key in set(moved) | set(held):
        assert moved.get(key, D(0)) == held.get(key, D(0)), key


async def test_every_run_and_wallet_reconciles_to_the_cent(tmp_path: Path) -> None:
    rig = await build(tmp_path, scripted())
    try:
        grid = (await rig.bots.start(GRID, GRID_RAW, "BTCUSDT", "1h", D(400))).record.config.run_id
        dca = (await rig.bots.start(DCA, DCA_RAW, "ETHUSDT", "1h", D(1000))).record.config.run_id
        rebalance = (await rig.bots.rebalance_start(REBALANCE_RAW)).record.config.agent_id
        agent = (
            await rig.agents.start(
                AgentStartRequest(
                    symbols=["BTCUSDT", "ETHUSDT"],
                    quote=D(500),
                    timeframe="1h",
                    driver=DRIVER_EXTERNAL,
                    silent_pause=False,  # no model answers the wake-ups: the person trades
                )
            )
        ).record.config.agent_id
        for index in range(FIRST, FIRST + len(BTC_PATH)):
            await rig.tick(index)
            await manual_steps(rig, index, agent)

        grid_stop = await rig.live.stop(grid, True)
        dca_stop = await rig.live.stop(dca, True)
        rebalance_stop = await rig.agents.stop(rebalance, True)
        agent_stop = await rig.agents.stop(agent, True)

        # Hand totals. Grid: 400 reserved, returned 425.8187 (+25.8187). DCA: 1,000 reserved,
        # returned 1,018.5255858 (+18.5255858). Agent: 500 reserved, 1 BTC bought at 96 and sold at
        # 106 (+10). The rebalance is the remainder of the spot identity below.
        assert grid_stop.released == {"USDT": D("425.8187")}
        assert dca_stop.released == {"USDT": D("1018.5255858")}
        assert agent_stop.released == {"USDT": D("510")}
        rebalance_back = rebalance_stop.released["USDT"]

        # Spot: 30,000 less the 2,900 reserved, plus what each run returned, plus the manual BNB
        # trade (bought 2 at 300 for 600, sold 2 at 330 for 660: +60).
        spot = rig.book.wallets.spot.balance("USDT").free
        returned = D("425.8187") + D("1018.5255858") + rebalance_back + D("510")
        assert spot == D(30000) - D(400 + 1000 + 1000 + 500) + returned + D(60)

        # No run keeps a wallet, and every coin is back in spot (the rebalance sold all on stop).
        assert {b.wallet for b in rig.book.balances()} == {"spot"}
        assert [b.asset for b in rig.book.balances()] == ["USDT"]
        ledger_matches_balances(rig)
    finally:
        await rig.close()
