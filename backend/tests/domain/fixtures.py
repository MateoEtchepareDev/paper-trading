from decimal import Decimal

from papertrading.domain.exchange.symbols import (
    LotSizeFilter,
    NotionalFilter,
    PriceFilter,
    SymbolInfo,
)
from papertrading.domain.models import OrderType

ALL_SPOT_TYPES = frozenset(OrderType)

BTCUSDT = SymbolInfo(
    symbol="BTCUSDT",
    base_asset="BTC",
    quote_asset="USDT",
    status="TRADING",
    base_precision=8,
    quote_precision=8,
    order_types=ALL_SPOT_TYPES,
    oco_allowed=True,
    oto_allowed=True,
    price_filter=PriceFilter(
        min_price=Decimal("0.01"),
        max_price=Decimal("1000000"),
        tick_size=Decimal("0.01"),
    ),
    lot_size=LotSizeFilter(
        min_qty=Decimal("0.00001"),
        max_qty=Decimal("9000"),
        step_size=Decimal("0.00001"),
    ),
    market_lot_size=LotSizeFilter(
        min_qty=Decimal("0"),
        max_qty=Decimal("9000"),
        step_size=Decimal("0"),
    ),
    notional=NotionalFilter(
        min_notional=Decimal("5"),
        apply_min_to_market=True,
        max_notional=Decimal("9000000"),
        apply_max_to_market=False,
        avg_price_mins=5,
    ),
)

ETHBTC = SymbolInfo(
    symbol="ETHBTC",
    base_asset="ETH",
    quote_asset="BTC",
    status="TRADING",
    base_precision=8,
    quote_precision=8,
    order_types=ALL_SPOT_TYPES,
    oco_allowed=True,
    oto_allowed=True,
    price_filter=PriceFilter(
        min_price=Decimal("0.00001"),
        max_price=Decimal("922327"),
        tick_size=Decimal("0.00001"),
    ),
    lot_size=LotSizeFilter(
        min_qty=Decimal("0.0001"),
        max_qty=Decimal("100000"),
        step_size=Decimal("0.0001"),
    ),
    market_lot_size=None,
    notional=NotionalFilter(
        min_notional=Decimal("0.0001"),
        apply_min_to_market=True,
        max_notional=Decimal("200"),
        apply_max_to_market=False,
        avg_price_mins=5,
    ),
)

BNBUSDT = SymbolInfo(
    symbol="BNBUSDT",
    base_asset="BNB",
    quote_asset="USDT",
    status="TRADING",
    base_precision=8,
    quote_precision=8,
    order_types=ALL_SPOT_TYPES,
    oco_allowed=True,
    oto_allowed=True,
    price_filter=PriceFilter(
        min_price=Decimal("0.1"),
        max_price=Decimal("100000"),
        tick_size=Decimal("0.1"),
    ),
    lot_size=LotSizeFilter(
        min_qty=Decimal("0.001"),
        max_qty=Decimal("100000"),
        step_size=Decimal("0.001"),
    ),
    market_lot_size=None,
    notional=NotionalFilter(
        min_notional=Decimal("5"),
        apply_min_to_market=True,
        max_notional=Decimal("9000000"),
        apply_max_to_market=False,
        avg_price_mins=5,
    ),
)
