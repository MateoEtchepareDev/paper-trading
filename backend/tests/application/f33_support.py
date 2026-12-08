"""F33 test support: a supervisor session over the F31 harness with a scripted strategy sandbox
(F16), fake saved strategies, a fake run registry and a fake overfitting guard. Optionally the
built-in runner (F32) answers the supervisor's wake-ups with a ScriptedModel.

Candles are the F31 ones: candle i opens at BASE + i * STEP, a session started at NOW wakes on
candle 600, and `tick(i)` moves the clock to the poll of candle i.
"""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from application.f31_support import (
    BASE,
    NOW,
    STEP,
    SYMBOL,
    FailingAgentStore,
    FakeCandles,
    _no_sleep,
    at,
    closed_at,
)
from application.f32_support import (
    PROMPT,
    MemorySecrets,
    PersonSettings,
    ScriptedModel,
    configure,
)
from application.paper_support import ZERO_FEES, Clock, book_event, make_book
from application.test_f16_live import Script, ScriptSandbox
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.application.agent_runner import AgentRunner
from papertrading.application.agents import AgentService, AllowRequest
from papertrading.application.briefing import BriefingService
from papertrading.application.live_control import LiveControl
from papertrading.application.model_settings import ModelSettingsService
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import RunRow
from papertrading.application.runs import RunStatus
from papertrading.application.strategies import ResolvedStrategy
from papertrading.application.supervisor import Supervisor
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.guard.warnings import Notice
from papertrading.domain.models import Candle

D = Decimal
SUPERVISE_PROMPT = "SUPERVISE PROMPT v1 (test)"
TREND = "trend"
MEAN = "mean"


def code_of(name: str, version: int) -> str:
    """The source a saved version stands for. The scripted sandbox runs it by this text."""
    return f"# {name}@{version}\n"


def buy_all_at(index: int) -> Script:
    def script(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
        if candle.t == at(index):
            return [
                {
                    "symbol": SYMBOL,
                    "side": "BUY",
                    "type": "MARKET",
                    "quote_order_qty": str(view.quote_free),
                }
            ]
        return []

    return script


def no_trades(candle: Candle, view: PortfolioView) -> list[dict[str, object]]:
    return []


class FakeStrategies:
    """Saved strategy versions by name@version. `resolve` returns the code; nothing else."""

    def __init__(self, saved: Sequence[tuple[str, int]]) -> None:
        self.saved = set(saved)

    async def resolve(self, ref: str) -> ResolvedStrategy:
        name, _, tail = ref.partition("@")
        version = int(tail)
        if (name, version) not in self.saved:
            from papertrading.domain.errors import DomainError, ErrorInfo

            raise DomainError(ErrorInfo(code="strategy_not_found", message=f"no {ref}"))
        return ResolvedStrategy(name, version, code_of(name, version))


@dataclass
class FakeRecord:
    """The part of a backtest run record the supervisor reads."""

    kind: str = "backtest"
    hold: str = "checked"  # the holdout state of this run: checked, unchecked or off
    notices: list[Notice] = field(default_factory=list[Notice])


class FakeRegistry:
    def __init__(self) -> None:
        self.rows: list[RunRow] = []
        self.records: dict[str, FakeRecord] = {}

    async def search(self, query: Any) -> tuple[list[RunRow], int]:
        found = [r for r in self.rows if r.strategy == query.strategy]
        return found, len(found)

    async def find(self, run_id: str) -> FakeRecord | None:
        return self.records.get(run_id)

    def add(
        self,
        name: str,
        version: int,
        run_id: str,
        *,
        warnings: int = 0,
        symbol: str = SYMBOL,
        timeframe: str = "1m",
        status: str = RunStatus.DONE.value,
        kind: str = "backtest",
        hold: str = "checked",
        ret: float = 12.0,
        drawdown: float = 4.0,
        sharpe: float = 1.1,
        round_trips: int = 7,
    ) -> None:
        self.rows.append(
            RunRow(
                run_id=run_id,
                created=0,
                status=status,
                strategy=name,
                strategy_version=version,
                symbol=symbol,
                timeframe=timeframe,
                start=BASE,
                end=BASE + 500 * STEP,
                params={},
                total_return_pct=ret,
                buy_and_hold_return_pct=None,
                max_drawdown_pct=drawdown,
                sharpe=sharpe,
                sortino=None,
                calmar=None,
                round_trips=round_trips,
                win_rate_pct=None,
                profit_factor=None,
                warnings=warnings,
            )
        )
        # As a real run: the guard's own notices, plus the holdout notice of its state.
        notices = [Notice(f"guard_{n}", "a guard warning") for n in range(warnings)]
        if hold in ("off", "unchecked"):
            notices.append(Notice(f"holdout_{hold}", "the holdout notice"))
        self.records[run_id] = FakeRecord(kind=kind, hold=hold, notices=notices)


class FakeGuard:
    def __init__(self, holdout_pct: float = 0.0) -> None:
        self._pct = holdout_pct

    def holdout_pct(self) -> float:
        return self._pct

    def holdout_state(self, record: FakeRecord) -> str:
        return record.hold


@dataclass
class Supervised:
    clock: Clock
    db: Database
    paper: PaperBook
    agents: AgentService
    live: LiveControl
    candles: FakeCandles
    store: FailingAgentStore
    sandbox: ScriptSandbox
    strategies: FakeStrategies
    registry: FakeRegistry
    guard: FakeGuard
    supervisor: Supervisor
    runner: AgentRunner | None = None
    model: Any = None
    extra: dict[str, Any] = field(default_factory=dict[str, Any])

    async def close(self) -> None:
        if self.runner is not None:
            await self.runner.close()
        await self.agents.close()
        await self.live.close()
        await self.paper.close()

    async def tick(self, index: int, ask: str = "100", bid: str = "99.9") -> None:
        """The poll of candle `index`: a fresh book, the closed candles near it take its ask as
        their close, then every session and every child run is polled once."""
        for near in (index - 1, index):
            self.candles.set_price(near, float(ask))
        self.clock.now = closed_at(index)
        await self.paper.live.handle(book_event(self.clock.now, [(ask, "1000")], [(bid, "1000")]))
        await self.agents.poll_all()
        await self.live.poll_all()

    def spot(self, asset: str) -> Decimal:
        return self.paper.wallets.spot.balance(asset).free

    def wallet_of(self, owner: str, asset: str) -> Decimal:
        return self.paper.wallets.reserved(owner).balance(asset).free

    def ledger_net(self, wallet: str, asset: str) -> Decimal:
        rows = self.paper.ledger(wallet, 1_000_000, 0)
        return sum(
            (
                r.free_delta + r.locked_delta
                for r in rows
                if r.asset == asset and r.wallet == wallet
            ),
            D(0),
        )

    async def settle(self) -> None:
        if self.runner is not None:
            await self.runner.settle()


async def build_supervised(
    db_dir: Path,
    *,
    by_code: Mapping[str, Script] | None = None,
    script: Script | None = None,
    saved: Sequence[tuple[str, int]] = ((TREND, 2), (MEAN, 1)),
    holdout_pct: float = 0.0,
    fail_on: int | None = None,
    live_limit: int = 5,
    now: int = NOW,
    initial: Mapping[str, Decimal] | None = None,
    model: Any = None,
    market: Any = None,
    sandbox_factory: Any = None,
) -> Supervised:
    clock = Clock(now)
    db = Database(db_dir / "db.sqlite")
    book, _, _ = make_book(
        db_dir / "db.sqlite",
        clock,
        fees={SYMBOL: ZERO_FEES},
        initial=initial or {"USDT": D("1000")},
        db=db,
    )
    candles = market if market is not None else FakeCandles()
    sandbox = (
        sandbox_factory(candles)
        if sandbox_factory is not None
        else ScriptSandbox(script or no_trades, by_code)
    )
    live = LiveControl(
        book, SqliteLiveStore(db), sandbox, candles, None, clock, live_limit, _no_sleep
    )
    store = FailingAgentStore(db, fail_on)
    agents = AgentService(book, store, candles, clock, live, _no_sleep)  # pyright: ignore[reportArgumentType]
    strategies = FakeStrategies(saved)
    registry = FakeRegistry()
    guard = FakeGuard(holdout_pct)
    supervisor = Supervisor(agents, live, strategies, registry, guard, clock)  # pyright: ignore[reportArgumentType]
    agents.attach_supervisor(supervisor)
    supervised = Supervised(
        clock=clock,
        db=db,
        paper=book,
        agents=agents,
        live=live,
        candles=candles,
        store=store,
        sandbox=sandbox,
        strategies=strategies,
        registry=registry,
        guard=guard,
        supervisor=supervisor,
        model=model,
    )
    if model is not None:
        _attach_runner(supervised, model)
    return supervised


def _attach_runner(s: Supervised, model: ScriptedModel) -> None:
    tickers = s.candles if hasattr(s.candles, "candles") else None
    core = Trading(s.paper, tickers, s.agents)  # pyright: ignore[reportArgumentType]
    briefing = BriefingService(core, WalletService(s.paper), s.clock.__call__)
    secrets = MemorySecrets()
    person = PersonSettings()

    def factory(_settings: Any, key: str | None) -> Any:
        return model

    settings = ModelSettingsService(person, secrets, factory)
    configure(settings, "ollama", True)
    runner = AgentRunner(
        s.agents,
        briefing,
        core,
        s.store,
        settings,
        s.clock.__call__,
        PROMPT,
        wait_cap_s=60.0,
        supervisor=s.supervisor,
        supervise_prompt=SUPERVISE_PROMPT,
    )
    s.agents.attach_driver(runner)
    s.runner = runner


def supervise_request(
    quote: str = "300",
    allowed: Sequence[AllowRequest] | None = None,
    timeframe: str = "4h",
    **overrides: Any,
) -> Any:
    from papertrading.application.agents import StartRequest

    values: dict[str, Any] = {
        "symbols": [SYMBOL],
        "quote": D(quote),
        "timeframe": timeframe,
        "by": "llm",
        "kind": "supervise",
        "allowed": list(allowed) if allowed is not None else [trend_allowed()],
    }
    values.update(overrides)
    return StartRequest(**values)


def trend_allowed(**ranges: Any) -> AllowRequest:
    from papertrading.domain.agent.limits import ParamRange

    return AllowRequest(
        name=TREND,
        version=2,
        ranges=ranges or {"fast": ParamRange(low=D(5), high=D(20))},
    )


async def wait_for(predicate: Any, rounds: int = 200) -> None:
    for _ in range(rounds):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")
