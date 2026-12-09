"""F25 futures backtest support: a 3-bracket BTCUSDT table, scripted trade and mark candles,
funding points, and a RunBacktest wired to the offline futures data and a scripted strategy.

Hour offsets are counted from START: offset 0 is the first simulated candle."""

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from domain.fixtures import BTCUSDT

from application.fakes import FakeClock, FakeSource, MemoryCandleStore, MemorySymbolStore
from papertrading.adapters.outbound.market_data.fake_market import FakeFutures
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.application.run_backtest import RunBacktest
from papertrading.application.runs import BacktestRequest, RunRegistry
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.engine.step import PortfolioView
from papertrading.domain.exchange.brackets import BracketBook, load_bracket_book
from papertrading.domain.models import Candle

HOUR = TIMEFRAME_MS["1h"]
T0 = 1_700_000_000_000 // HOUR * HOUR
WARM = 500
SIM = 40
START = T0 + WARM * HOUR
END = START + SIM * HOUR
NOW = END + 10 * HOUR
SYMBOLS = {"BTCUSDT": BTCUSDT}

# Hand values: bracket 1 is 0 to 50,000 at 125x, MMR 0.4%; bracket 2 is 50,000 to 250,000 at
# 100x, MMR 0.5% with cum 50; bracket 3 is open above at 50x, MMR 1% with cum 1,300.
TABLE_A: dict[str, Any] = {
    "version": "test-a",
    "generic": {
        "approximate": True,
        "brackets": [
            {"floor": "0", "cap": "50000", "max_leverage": 125, "mmr": "0.004", "cum": "0"},
            {"floor": "50000", "cap": "250000", "max_leverage": 100, "mmr": "0.005", "cum": "50"},
            {"floor": "250000", "cap": None, "max_leverage": 50, "mmr": "0.01", "cum": "1300"},
        ],
    },
    "symbols": {},
}

# The same shape with higher margin rates: cum 500 = 50,000 x (2% - 1%), 3000 = 500 + 250,000 x 1%.
TABLE_B: dict[str, Any] = {
    "version": "test-b",
    "generic": {
        "approximate": True,
        "brackets": [
            {"floor": "0", "cap": "50000", "max_leverage": 125, "mmr": "0.01", "cum": "0"},
            {"floor": "50000", "cap": "250000", "max_leverage": 100, "mmr": "0.02", "cum": "500"},
            {"floor": "250000", "cap": None, "max_leverage": 50, "mmr": "0.03", "cum": "3000"},
        ],
    },
    "symbols": {},
}

Changes = Mapping[int, tuple[float, float, float, float]]  # offset -> (open, high, low, close)
Strategy = Callable[[Candle, PortfolioView], Sequence[Mapping[str, object]]]


def book(data: Mapping[str, Any]) -> BracketBook:
    return load_bracket_book(dict(data))


def offset_of(t: int) -> int:
    return (t - START) // HOUR


def series(price: float = 50000.0, changes: Changes | None = None) -> list[Candle]:
    """One candle per hour from the warm-up to END: flat at `price` unless `changes` says more."""
    moves = changes or {}
    candles: list[Candle] = []
    for index in range(WARM + SIM):
        t = T0 + index * HOUR
        o, h, low, c = moves.get(offset_of(t), (price, price, price, price))
        candles.append(Candle(t=t, o=o, h=h, l=low, c=c, v=10.0))
    return candles


def funding_at(offset: int, rate: str) -> FundingPoint:
    return FundingPoint(START + offset * HOUR, Decimal(rate))


def at(plan: Mapping[int, Sequence[Mapping[str, object]]]) -> Strategy:
    """A strategy that sends the intents planned for each hour offset, and nothing otherwise."""

    def strategy(candle: Candle, view: PortfolioView) -> Sequence[Mapping[str, object]]:
        return plan.get(offset_of(candle.t), [])

    return strategy


class ScriptedSession:
    def __init__(self, strategy: Strategy) -> None:
        self._strategy = strategy
        self.params: Mapping[str, object] = {}
        self.warmup = 0

    async def step(
        self, candle: Candle, view: PortfolioView
    ) -> tuple[list[dict[str, object]], list[str]]:
        return [dict(intent) for intent in self._strategy(candle, view)], []

    async def close(self) -> None:
        return None


class ScriptedSandbox:
    def __init__(self, strategy: Strategy) -> None:
        self._strategy = strategy

    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: object,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> ScriptedSession:
        return ScriptedSession(self._strategy)


def build(
    strategy: Strategy,
    *,
    trades: Sequence[Candle] | None = None,
    marks: Sequence[Candle] | None = None,
    funding: Sequence[FundingPoint] = (),
    brackets: Callable[[], BracketBook] | None = None,
) -> RunBacktest:
    clock = FakeClock(NOW)
    source = FakeSource({"BTCUSDT": BTCUSDT}, NOW)
    source.add("BTCUSDT", "1h", list(trades or series()))
    futures = FakeFutures(
        clock.__call__,
        marks={"BTCUSDT": list(marks or series())},
        funding={"BTCUSDT": list(funding)},
    )
    market = MarketDataService(
        source,
        MemoryCandleStore(),
        MemorySymbolStore(),
        clock=clock.__call__,
        futures=futures,
    )
    return RunBacktest(
        market,
        ScriptedSandbox(strategy),
        RunRegistry(),
        clock=clock.__call__,
        brackets=brackets or (lambda: book(TABLE_A)),
    )


def request(**overrides: object) -> BacktestRequest:
    base: dict[str, object] = {
        "code": "scripted",
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "start": START,
        "end": END,
        "market": "futures",
        "leverage": 20,
        "slippage_bps": Decimal("0"),
        "initial_quote": Decimal("10000"),
    }
    base.update(overrides)
    return BacktestRequest(**base)  # type: ignore[arg-type]


def market_order(side: str, qty: str, **extra: object) -> dict[str, object]:
    return {"side": side, "type": "MARKET", "quantity": qty, **extra}
