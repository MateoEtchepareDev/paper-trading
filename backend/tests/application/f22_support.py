"""F22 fixtures: a deterministic strategy whose return per combination is known by hand.

Candles: hour k has price p_k = 100 + 10k for k >= 1, and p_0 = 110 (see price()), so p_1 = 110.
With zero fees and
zero slippage (the fixture market and the request), a market order placed on candle N fills at the
open of candle N+1.

Strategy with parameters qty and ext (defaults 1 and 2):
- candle 0: buy qty at p_1 = 110;
- candle ext: sell everything, filled at p_(ext+1).
Final equity = 10000 + qty * (p_(ext+1) - 110), so the total return in percent is
qty * (p_(ext+1) - 110) / 100. With the price path above that is qty * ext / 10.

The spike path sets p_12 = 1000: then (qty, ext=11) returns qty * (1000 - 110) / 100 = qty * 8.9.
The combination (qty=2, ext=7) raises a strategy error at its sell, so it fails.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from domain.fixtures import BTCUSDT

from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.guard_store import SqliteGuardStore
from papertrading.adapters.outbound.storage.run_store import SqliteRunStore
from papertrading.adapters.outbound.storage.strategy_store import SqliteStrategyStore
from papertrading.adapters.outbound.storage.sweep_store import SqliteSweepStore
from papertrading.application.get_guide import GetGuide
from papertrading.application.guard import GuardService
from papertrading.application.jobs import JobRunner
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS, SandboxSession
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import RunRegistry
from papertrading.application.strategies import StrategyService, ValidateStrategy
from papertrading.application.sweeps import SweepService
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle
from papertrading.services import Services

HOUR = TIMEFRAME_MS["1h"]
T0 = 1_700_000_000_000 // HOUR * HOUR
CANDLES = 14
START = T0
END = T0 + CANDLES * HOUR
NOW = END + 10 * HOUR
DEFAULTS: dict[str, object] = {"qty": 1, "ext": 2}
SPIKE_HOUR = 12
ADMIN_TOKEN = "t" * 43
CODE = "# f22 fixture strategy"


def price(hour: int, spike: bool) -> float:
    if hour == 0:
        return 110.0  # the buy is locked at this close (plus a buffer), so it must cover p_1
    if spike and hour == SPIKE_HOUR:
        return 1000.0
    return 100.0 + 10.0 * hour


def candles(spike: bool) -> list[Candle]:
    return [
        Candle(
            t=T0 + k * HOUR,
            o=price(k, spike),
            h=price(k, spike),
            l=price(k, spike),
            c=price(k, spike),
            v=1000.0,
        )
        for k in range(CANDLES)
    ]


class ZeroFeeSource(FakeSource):
    async def fetch_fees(self) -> dict[str, FeeSchedule]:
        zero = FeeSchedule(maker=Decimal(0), taker=Decimal(0))
        return {symbol: zero for symbol in self.symbols_info}


class F22Session:
    def __init__(self, params: Mapping[str, object]) -> None:
        self.params: Mapping[str, object] = dict(params)
        self.warmup = 0
        self.closed = False

    async def step(
        self, candle: Candle, view: PortfolioView
    ) -> tuple[list[dict[str, object]], list[str]]:
        hour = (candle.t - T0) // HOUR
        qty, ext = self.params["qty"], self.params["ext"]
        if hour == 0 and view.base_total == 0:
            return [{"side": "BUY", "type": "MARKET", "quantity": str(qty)}], []
        if hour == ext and view.base_total > 0:
            if qty == 2 and ext == 7:
                raise DomainError(
                    ErrorInfo(
                        code="strategy_exception",
                        message="ZeroDivisionError: division by zero",
                        hint="guard the division, for example with `if denominator > 0`",
                        details={"line": "9"},
                    )
                )
            return [{"side": "SELL", "type": "MARKET", "quantity": str(view.base_total)}], []
        return [], []

    async def close(self) -> None:
        self.closed = True


class F22Sandbox:
    """Opens F22Session. The probe opens with no parameters and is never gated."""

    def __init__(self, gate: asyncio.Event | None = None) -> None:
        self.gate = gate
        self.waiting = 0
        self.sessions: list[F22Session] = []

    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: SymbolInfo,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> SandboxSession:
        if params and self.gate is not None:
            self.waiting += 1
            await self.gate.wait()
        unknown = set(params) - set(DEFAULTS)
        if unknown:
            raise DomainError(
                ErrorInfo(
                    code="strategy_params", message=f"Unknown parameter {sorted(unknown)[0]}."
                )
            )
        session = F22Session({**DEFAULTS, **params})
        self.sessions.append(session)
        return session

    def active(self) -> int:
        return sum(1 for session in self.sessions if not session.closed)


@dataclass
class Rig:
    db: Database
    market: MarketDataService
    sandbox: F22Sandbox
    registry: RunRegistry
    guard: GuardService
    backtests: RunBacktest
    sweeps: SweepService
    clock: Any

    def attempts(self) -> int:
        rows = self.db.query("SELECT COUNT(*) AS n FROM attempts WHERE epoch = 1")
        return int(rows[0]["n"])

    def sweep_rows(self) -> int:
        return int(self.db.query("SELECT COUNT(*) AS n FROM sweeps")[0]["n"])


def build_rig(
    db_path: Any, spike: bool = False, gate: asyncio.Event | None = None, holdout_pct: float = 0.0
) -> Rig:
    source = ZeroFeeSource({"BTCUSDT": BTCUSDT}, NOW)
    source.add("BTCUSDT", "1h", candles(spike))
    clock = FakeClock(NOW).__call__
    market = MarketDataService(
        source, MemoryCandleStore(), MemorySymbolStore(), clock=FakeClock(NOW)
    )
    sandbox = F22Sandbox(gate)
    db = Database(db_path)
    registry = RunRegistry(store=SqliteRunStore(db))
    guard = GuardService(SqliteGuardStore(db), market, clock, initial_holdout_pct=holdout_pct)
    backtests = RunBacktest(market, sandbox, registry, clock, guard)
    sweeps = SweepService(SqliteSweepStore(db), backtests, registry, market, sandbox, guard, clock)
    return Rig(db, market, sandbox, registry, guard, backtests, sweeps, clock)


def services_for(rig: Rig) -> Services:
    """The full service set over the rig, for the MCP and REST surfaces."""
    clock = rig.clock
    db = rig.db
    strategies = StrategyService(SqliteStrategyStore(db), rig.sandbox, rig.market, clock)
    return Services(
        market=rig.market,
        sandbox=rig.sandbox,
        registry=rig.registry,
        jobs=JobRunner(),
        guide=GetGuide("guide text", {}, rig.market, rig.guard),
        validate=ValidateStrategy(rig.market, rig.sandbox, clock, rig.guard),
        backtests=rig.backtests,
        strategies=strategies,
        max_wait_s=600.0,
        guard=rig.guard,
        max_live_runs=3,
        admin_token=ADMIN_TOKEN,
        allowed_hosts=(),
        sweeps=rig.sweeps,
    )
