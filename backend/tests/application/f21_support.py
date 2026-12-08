"""F21 test support: the real strategy SDK, loader and runner in-process (no socket, no Docker).

`run_scripted` drives a bot over hand-made candles through the same drive() loop, Engine, candle
matcher and fee model that a backtest uses, so the numbers the tests check are the real ones."""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from domain.fixtures import BTCUSDT

from papertrading.adapters.outbound.sandbox.session import SandboxSessionAdapter, symbol_payload
from papertrading.application.run_backtest import drive
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle
from pt_protocol.messages import Candle as WireCandle
from pt_sandbox.loader import load_strategy
from pt_sandbox.runner import Runtime
from pt_sdk.context import Symbol

HOUR = 3_600_000
T0 = 1_700_000_000_000 // HOUR * HOUR
SYMBOLS = {"BTCUSDT": BTCUSDT}
ZERO_FEES = FeeSchedule(maker=Decimal(0), taker=Decimal(0))
FEE = FeeSchedule()  # 0.1% maker and taker, as in the app by default


class InProcessClient:
    """Stands in for SandboxClient: each candle goes to the real Runtime."""

    def __init__(self, code: str, params: Mapping[str, Any], symbol: SymbolInfo) -> None:
        strategy = load_strategy(code, dict(params))
        self._runtime = Runtime(strategy, Symbol.from_dict(symbol_payload(symbol)), 500)
        self._runtime.start([])
        self.params: dict[str, object] = dict(vars(strategy.p))
        self.warmup = max(0, strategy.warmup)

    async def send_candle(self, wire: WireCandle) -> Any:
        return self._runtime.step(wire)

    async def close(self) -> None:
        return None


class InProcessSandbox:
    async def open(
        self,
        code: str,
        params: Mapping[str, object],
        symbol: SymbolInfo,
        seed: int,
        warmup: Sequence[Candle],
        limits: Mapping[str, int],
    ) -> SandboxSessionAdapter:
        client = InProcessClient(code, params, symbol)
        return SandboxSessionAdapter(
            client,  # type: ignore[arg-type]
            client.params,
            client.warmup,
            symbol.lot_size.step_size,
        )


def bar(index: int, o: float, h: float, low: float, c: float, v: float = 10.0) -> Candle:
    """Candle number `index` on the hourly grid from T0."""
    return Candle(t=T0 + index * HOUR, o=o, h=h, l=low, c=c, v=v)


def flat_path(prices: Sequence[float]) -> list[Candle]:
    """One candle per price with open = high = low = close = price."""
    return [bar(i, p, p, p, p) for i, p in enumerate(prices)]


def settings(
    quote: Decimal,
    *,
    fees: FeeSchedule = ZERO_FEES,
    slippage_bps: Decimal = Decimal(0),
) -> BacktestSettings:
    return BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": quote, "BTC": Decimal(0)},
        fees=fees,
        slippage_bps=slippage_bps,
    )


async def run_scripted(
    code: str,
    params: Mapping[str, object],
    candles: Sequence[Candle],
    config: BacktestSettings,
) -> tuple[Engine, list[str]]:
    engine = Engine(config, SYMBOLS)
    session = await InProcessSandbox().open(code, params, BTCUSDT, 0, [], {})
    logs: list[str] = []
    await drive(session, engine, candles, logs)
    return engine, logs


def fills_of(engine: Engine) -> list[tuple[str, float, float]]:
    """(side, price, qty) of every fill, in order."""
    return [(str(f.side), float(f.price), float(f.qty)) for f in engine.account.fills()]


def open_of(engine: Engine) -> list[tuple[str, float, float]]:
    return [
        (str(o.side), float(o.price or 0), float(o.orig_qty)) for o in engine.account.open_orders()
    ]


def balances_of(engine: Engine) -> dict[str, Decimal]:
    return {b.asset: b.total for b in engine.wallet.balances()}
