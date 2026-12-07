from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine, EquityPoint, PortfolioView
from papertrading.domain.errors import ErrorInfo
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Balance, Candle, Fill, Order

Strategy = Callable[[Candle, PortfolioView], Sequence[Mapping[str, object]]]


@dataclass(frozen=True)
class BacktestResult:
    orders: list[Order]
    fills: list[Fill]
    equity_curve: list[EquityPoint]
    rejected: list[ErrorInfo]
    ambiguous_candles: int
    final_balances: list[Balance]


def run_backtest(
    candles: Sequence[Candle],
    settings: BacktestSettings,
    symbols: Mapping[str, SymbolInfo],
    strategy: Strategy,
) -> BacktestResult:
    engine = Engine(settings, symbols)
    for candle in candles:
        view = engine.process(candle)
        intents = strategy(candle, view)
        engine.submit(intents, candle)
    orders = sorted(
        [*engine.account.history(), *engine.account.open_orders()],
        key=lambda order: order.order_id,
    )
    return BacktestResult(
        orders=orders,
        fills=engine.account.fills(),
        equity_curve=engine.equity_curve,
        rejected=engine.rejected,
        ambiguous_candles=engine.matcher.ambiguous_candles,
        final_balances=engine.wallet.balances(),
    )
