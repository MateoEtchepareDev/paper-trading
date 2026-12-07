from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from papertrading.domain.exchange.fees import FeeSchedule


@dataclass(frozen=True)
class BacktestSettings:
    symbol: str
    initial_balances: Mapping[str, Decimal]
    fees: FeeSchedule = field(default_factory=FeeSchedule)
    slippage_bps: Decimal = Decimal("2")
    half_spread_bps: Decimal = Decimal("0")
    max_volume_pct: Decimal | None = None
