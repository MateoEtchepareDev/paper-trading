import json
import os
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import (
    LotSizeFilter,
    NotionalFilter,
    PriceFilter,
    SymbolInfo,
)
from papertrading.domain.models import OrderType


class JsonSymbolInfoStore:
    def __init__(self, data_dir: Path) -> None:
        self._root = data_dir / "symbols"

    def load(
        self, exchange: str
    ) -> tuple[dict[str, SymbolInfo], dict[str, FeeSchedule], int] | None:
        path = self._path(exchange)
        if not path.exists():
            return None
        doc = json.loads(path.read_text(encoding="utf-8"))
        symbols = {s["symbol"]: _decode_symbol(s) for s in doc["symbols"]}
        fees = {sym: _decode_fee(f) for sym, f in doc["fees"].items()}
        return symbols, fees, int(doc["fetched_at"])

    def save(
        self,
        exchange: str,
        symbols: Mapping[str, SymbolInfo],
        fees: Mapping[str, FeeSchedule],
        fetched_at: int,
    ) -> None:
        doc = {
            "fetched_at": fetched_at,
            "symbols": [_encode_symbol(info) for info in symbols.values()],
            "fees": {sym: _encode_fee(fee) for sym, fee in fees.items()},
        }
        path = self._path(exchange)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)

    def _path(self, exchange: str) -> Path:
        return self._root / f"{exchange}.json"


def _dec(value: Decimal) -> str:
    return str(value)


def _encode_lot(lot: LotSizeFilter | None) -> dict[str, str] | None:
    if lot is None:
        return None
    return {
        "min_qty": _dec(lot.min_qty),
        "max_qty": _dec(lot.max_qty),
        "step_size": _dec(lot.step_size),
    }


def _decode_lot(data: dict[str, str]) -> LotSizeFilter:
    return LotSizeFilter(
        min_qty=Decimal(data["min_qty"]),
        max_qty=Decimal(data["max_qty"]),
        step_size=Decimal(data["step_size"]),
    )


def _decode_optional_lot(data: dict[str, str] | None) -> LotSizeFilter | None:
    return None if data is None else _decode_lot(data)


def _encode_symbol(info: SymbolInfo) -> dict[str, Any]:
    notional = info.notional
    return {
        "symbol": info.symbol,
        "venue": info.venue,
        "asset_class": info.asset_class,
        "base_asset": info.base_asset,
        "quote_asset": info.quote_asset,
        "status": info.status,
        "base_precision": info.base_precision,
        "quote_precision": info.quote_precision,
        "order_types": sorted(info.order_types),
        "oco_allowed": info.oco_allowed,
        "oto_allowed": info.oto_allowed,
        "price_filter": {
            "min_price": _dec(info.price_filter.min_price),
            "max_price": _dec(info.price_filter.max_price),
            "tick_size": _dec(info.price_filter.tick_size),
        },
        "lot_size": _encode_lot(info.lot_size),
        "market_lot_size": _encode_lot(info.market_lot_size),
        "notional": None
        if notional is None
        else {
            "min_notional": _dec(notional.min_notional),
            "apply_min_to_market": notional.apply_min_to_market,
            "max_notional": _dec(notional.max_notional),
            "apply_max_to_market": notional.apply_max_to_market,
            "avg_price_mins": notional.avg_price_mins,
        },
    }


def _decode_symbol(data: dict[str, Any]) -> SymbolInfo:
    price = data["price_filter"]
    notional = data["notional"]
    return SymbolInfo(
        symbol=data["symbol"],
        base_asset=data["base_asset"],
        quote_asset=data["quote_asset"],
        status=data["status"],
        base_precision=int(data["base_precision"]),
        quote_precision=int(data["quote_precision"]),
        order_types=frozenset(OrderType(name) for name in data["order_types"]),
        oco_allowed=bool(data["oco_allowed"]),
        oto_allowed=bool(data["oto_allowed"]),
        price_filter=PriceFilter(
            min_price=Decimal(price["min_price"]),
            max_price=Decimal(price["max_price"]),
            tick_size=Decimal(price["tick_size"]),
        ),
        lot_size=_decode_lot(data["lot_size"]),
        market_lot_size=_decode_optional_lot(data["market_lot_size"]),
        notional=None
        if notional is None
        else NotionalFilter(
            min_notional=Decimal(notional["min_notional"]),
            apply_min_to_market=bool(notional["apply_min_to_market"]),
            max_notional=Decimal(notional["max_notional"]),
            apply_max_to_market=bool(notional["apply_max_to_market"]),
            avg_price_mins=int(notional["avg_price_mins"]),
        ),
        venue=str(data.get("venue", "binance")),
        asset_class=str(data.get("asset_class", "crypto")),
    )


def _encode_fee(fee: FeeSchedule) -> dict[str, Any]:
    return {
        "maker": _dec(fee.maker),
        "taker": _dec(fee.taker),
        "bnb_discount": _dec(fee.bnb_discount),
        "use_bnb": fee.use_bnb,
    }


def _decode_fee(data: dict[str, Any]) -> FeeSchedule:
    return FeeSchedule(
        maker=Decimal(data["maker"]),
        taker=Decimal(data["taker"]),
        bnb_discount=Decimal(data["bnb_discount"]),
        use_bnb=bool(data["use_bnb"]),
    )
