from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from papertrading.domain.exchange.symbols import (
    LotSizeFilter,
    NotionalFilter,
    PriceFilter,
    SymbolInfo,
)
from papertrading.domain.models import OrderType

_ORDER_TYPES = {member.value for member in OrderType}


def parse_symbol_info(raw: Mapping[str, Any]) -> SymbolInfo:
    filters = _filters_by_type(raw)
    price = filters["PRICE_FILTER"]
    lot = filters["LOT_SIZE"]
    return SymbolInfo(
        symbol=str(raw["symbol"]),
        base_asset=str(raw["baseAsset"]),
        quote_asset=str(raw["quoteAsset"]),
        status=str(raw["status"]),
        base_precision=int(raw["baseAssetPrecision"]),
        quote_precision=int(raw["quoteAssetPrecision"]),
        order_types=frozenset(
            OrderType(name) for name in raw.get("orderTypes", []) if name in _ORDER_TYPES
        ),
        oco_allowed=bool(raw.get("ocoAllowed", False)),
        oto_allowed=bool(raw.get("otoAllowed", False)),
        price_filter=PriceFilter(
            min_price=_dec(price["minPrice"]),
            max_price=_dec(price["maxPrice"]),
            tick_size=_dec(price["tickSize"]),
        ),
        lot_size=_lot(lot),
        market_lot_size=_lot(filters["MARKET_LOT_SIZE"]) if "MARKET_LOT_SIZE" in filters else None,
        notional=_notional(filters),
    )


def _filters_by_type(raw: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(item["filterType"]): item for item in raw.get("filters", [])}


def _dec(value: Any) -> Decimal:
    return Decimal(str(value))


def _lot(item: Mapping[str, Any]) -> LotSizeFilter:
    return LotSizeFilter(
        min_qty=_dec(item["minQty"]),
        max_qty=_dec(item["maxQty"]),
        step_size=_dec(item["stepSize"]),
    )


def _notional(filters: Mapping[str, Mapping[str, Any]]) -> NotionalFilter | None:
    if "NOTIONAL" in filters:
        item = filters["NOTIONAL"]
        return NotionalFilter(
            min_notional=_dec(item["minNotional"]),
            apply_min_to_market=bool(item["applyMinToMarket"]),
            max_notional=_dec(item["maxNotional"]),
            apply_max_to_market=bool(item["applyMaxToMarket"]),
            avg_price_mins=int(item["avgPriceMins"]),
        )
    if "MIN_NOTIONAL" in filters:
        item = filters["MIN_NOTIONAL"]
        return NotionalFilter(
            min_notional=_dec(item["minNotional"]),
            apply_min_to_market=bool(item["applyToMarket"]),
            max_notional=Decimal("0"),
            apply_max_to_market=False,
            avg_price_mins=int(item["avgPriceMins"]),
        )
    return None
