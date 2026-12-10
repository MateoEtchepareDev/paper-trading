"""F26 B2 test support: a Futures Grid through the real SDK, the futures engine, the candle
matcher and the funding and liquidation rules, in-process (no socket, no Docker).

`run_futures_bot` runs the bot's own source (FUTURES_GRID_CODE) through the same drive() loop a
futures backtest uses, with the bot's stop-on-liquidation rule on. Matcher rules (as in F21):
a market order fills at the next candle's open; a limit buy fills when a later low is strictly
below its price, a limit sell when a later high is strictly above it. Zero fees and slippage
unless a test says so. Time offsets are hours from T0.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from domain.fixtures import BTCUSDT

from application.f21_support import InProcessSandbox, bar, flat_path
from application.f25_support import TABLE_A, book
from papertrading.application.run_backtest import drive
from papertrading.bots.futures_grid import FUTURES_GRID_CODE
from papertrading.bots.params import FUTURES_GRID, strategy_params, validate_bot_params
from papertrading.domain.engine.settings import BacktestSettings, FundingPoint, FuturesRun
from papertrading.domain.engine.step import Engine
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import MarginMode, PositionMode
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle

HOUR = 3_600_000
SYMBOLS: dict[str, SymbolInfo] = {"BTCUSDT": BTCUSDT}
ZERO_FEES = FeeSchedule(maker=Decimal(0), taker=Decimal(0))
FEE = FeeSchedule()  # 0.1% maker and taker, as in the app by default


def settings_for(
    raw: Mapping[str, object],
    quote: Decimal,
    *,
    fees: FeeSchedule = ZERO_FEES,
    marks: Sequence[Candle] = (),
    funding: Sequence[FundingPoint] = (),
) -> BacktestSettings:
    values = validate_bot_params(FUTURES_GRID, raw)
    return BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": quote, "BTC": Decimal(0)},
        fees=fees,
        slippage_bps=Decimal(0),
        futures=FuturesRun(
            leverage=int(str(values["leverage"])),
            margin_mode=MarginMode.ISOLATED,
            position_mode=PositionMode.ONE_WAY,
            trigger_price_type="LAST",
            brackets=book(TABLE_A),
            marks={c.t: c for c in marks},
            funding=list(funding),
            step_ms=HOUR,
        ),
    )


async def run_futures_bot(
    raw: Mapping[str, object],
    candles: Sequence[Candle],
    *,
    quote: Decimal = Decimal("10000"),
    fees: FeeSchedule = ZERO_FEES,
    marks: Sequence[Candle] | None = None,
    funding: Sequence[FundingPoint] = (),
) -> tuple[Engine, list[str]]:
    """Run the bot over the candles. Marks default to the candles themselves."""
    params = strategy_params(FUTURES_GRID, validate_bot_params(FUTURES_GRID, raw))
    config = settings_for(raw, quote, fees=fees, marks=marks or candles, funding=funding)
    engine = Engine(config, SYMBOLS)
    session = await InProcessSandbox().open(FUTURES_GRID_CODE, params, BTCUSDT, 0, [], {})
    logs: list[str] = []
    await drive(session, engine, candles, logs, stop_on_liquidation=True)
    return engine, logs


def futures_fills(engine: Engine) -> list[tuple[str, float, float]]:
    """(side, price, qty) of every fill, in order."""
    return [(str(f.side), float(f.price), float(f.qty)) for f in engine.account.fills()]


def futures_open(engine: Engine) -> list[tuple[str, float, float, bool]]:
    """(side, price, qty, reduce_only) of every open order."""
    return [
        (str(o.side), float(o.price or 0), float(o.orig_qty), bool(o.reduce_only))
        for o in engine.account.open_orders()
    ]


def net_position(engine: Engine) -> float:
    """The signed size of the symbol's position at the end of the run."""
    assert engine.futures_account is not None
    return float(engine.futures_account.net_size("BTCUSDT"))


def path(points: Sequence[tuple[float, float, float, float]]) -> list[Candle]:
    """Hourly candles from (open, high, low, close) rows, from T0."""
    return [bar(i, o, h, low, c) for i, (o, h, low, c) in enumerate(points)]


def flat(prices: Sequence[float]) -> list[Candle]:
    return flat_path(prices)


def base_params(**overrides: Any) -> dict[str, object]:
    """A 2-grid bot on 100 to 200: levels 100, 150, 200. Investment 1,800 at 1x makes each level's
    share 1,800 / 3 = 600 of notional. Pair 0 (100-150) holds 600 / 150 = 4 BTC, pair 1 (150-200)
    600 / 200 = 3 BTC. Every resting order is at most 600 of notional, so 3 orders fit in 1,800."""
    raw: dict[str, object] = {
        "investment": 1800,
        "leverage": 1,
        "lower_price": 100,
        "upper_price": 200,
        "grids": 2,
        "mode": "arithmetic",
        "direction": "neutral",
    }
    raw.update(overrides)
    return raw
