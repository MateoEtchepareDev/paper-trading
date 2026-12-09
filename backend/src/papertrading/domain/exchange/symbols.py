from dataclasses import dataclass
from decimal import Decimal

from papertrading.domain.models import OrderType


@dataclass(frozen=True, slots=True)
class PriceFilter:
    min_price: Decimal
    max_price: Decimal
    tick_size: Decimal


@dataclass(frozen=True, slots=True)
class LotSizeFilter:
    min_qty: Decimal
    max_qty: Decimal
    step_size: Decimal


@dataclass(frozen=True, slots=True)
class NotionalFilter:
    min_notional: Decimal
    apply_min_to_market: bool
    max_notional: Decimal
    apply_max_to_market: bool
    avg_price_mins: int


@dataclass(frozen=True, slots=True)
class SymbolInfo:
    symbol: str
    base_asset: str
    quote_asset: str
    status: str
    base_precision: int
    quote_precision: int
    order_types: frozenset[OrderType]
    oco_allowed: bool
    oto_allowed: bool
    price_filter: PriceFilter
    lot_size: LotSizeFilter
    market_lot_size: LotSizeFilter | None
    notional: NotionalFilter | None
    venue: str = "binance"
    asset_class: str = "crypto"
