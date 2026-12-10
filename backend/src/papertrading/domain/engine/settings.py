from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from papertrading.domain.exchange.brackets import BracketBook
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import MarginMode, PositionMode
from papertrading.domain.exchange.margin import MarginTerms
from papertrading.domain.models import Candle


@dataclass(frozen=True)
class FundingPoint:
    """One historical funding rate: it applies to the candle that contains `time`."""

    time: int
    rate: Decimal


@dataclass(frozen=True)
class FuturesRun:
    """F25 inputs of a futures backtest: the modes, the brackets, and the mark and funding data.

    marks is keyed by candle open time; step_ms is the timeframe, to find the candle of a funding
    time and the mark candle at a funding time (its open)."""

    leverage: int
    margin_mode: MarginMode
    position_mode: PositionMode
    trigger_price_type: str
    brackets: BracketBook
    marks: Mapping[int, Candle]
    funding: Sequence[FundingPoint]
    step_ms: int


@dataclass(frozen=True)
class BacktestSettings:
    symbol: str
    initial_balances: Mapping[str, Decimal]
    fees: FeeSchedule = field(default_factory=FeeSchedule)
    slippage_bps: Decimal = Decimal("2")
    half_spread_bps: Decimal = Decimal("0")
    max_volume_pct: Decimal | None = None
    futures: FuturesRun | None = None
    # F26: the BNBUSDT close at each candle time, for BNB fees. None (or empty) when the run has
    # no BNBUSDT candles: the fee is then paid in the received asset.
    bnb_closes: Mapping[int, Decimal] | None = None
    # F28: the spot margin account of a margin backtest (the wallet is its collateral). None for
    # spot and futures runs.
    margin: MarginTerms | None = None
