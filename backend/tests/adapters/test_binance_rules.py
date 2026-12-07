import json
from decimal import Decimal
from pathlib import Path

import pytest

from papertrading.adapters.outbound.market_data.binance_rules import parse_symbol_info
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.rules import validate_order
from papertrading.domain.models import OrderRequest, OrderType, Side

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "binance_exchange_info_sample.json"


def _raw(symbol: str) -> dict[str, object]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return next(item for item in data["symbols"] if item["symbol"] == symbol)


def test_btcusdt_filters_match_binance() -> None:
    info = parse_symbol_info(_raw("BTCUSDT"))
    assert info.symbol == "BTCUSDT"
    assert (info.base_asset, info.quote_asset, info.status) == ("BTC", "USDT", "TRADING")
    assert info.price_filter.tick_size == Decimal("0.01")
    assert info.price_filter.min_price == Decimal("0.01")
    assert info.lot_size.step_size == Decimal("0.00001")
    assert info.lot_size.min_qty == Decimal("0.00001")
    assert info.market_lot_size is not None
    assert info.market_lot_size.max_qty == Decimal("176.78918975")
    assert info.notional is not None
    assert info.notional.min_notional == Decimal("5")
    assert info.notional.apply_min_to_market is True
    assert info.notional.apply_max_to_market is False
    assert info.oco_allowed and info.oto_allowed


def test_ethbtc_has_small_notional_and_quote_btc() -> None:
    info = parse_symbol_info(_raw("ETHBTC"))
    assert info.quote_asset == "BTC"
    assert info.notional is not None
    assert info.notional.min_notional == Decimal("0.0001")


def test_order_types_are_parsed_and_known() -> None:
    from papertrading.domain.models import LIMIT_TYPES

    info = parse_symbol_info(_raw("BNBUSDT"))
    assert OrderType.LIMIT_MAKER in info.order_types
    assert info.order_types >= LIMIT_TYPES


def test_unknown_order_type_and_filter_are_ignored() -> None:
    raw = dict(_raw("BTCUSDT"))
    raw["orderTypes"] = ["MARKET", "SOMETHING_NEW"]
    raw["filters"] = [
        *raw["filters"],  # type: ignore[list-item]
        {"filterType": "BRAND_NEW_FILTER", "x": 1},
    ]
    info = parse_symbol_info(raw)
    assert info.order_types == frozenset({OrderType.MARKET})


def test_legacy_min_notional_maps_to_notional_filter() -> None:
    raw = dict(_raw("BTCUSDT"))
    raw["filters"] = [
        item
        for item in raw["filters"]  # type: ignore[union-attr]
        if item["filterType"] != "NOTIONAL"
    ] + [
        {
            "filterType": "MIN_NOTIONAL",
            "minNotional": "10.00000000",
            "applyToMarket": False,
            "avgPriceMins": 5,
        }
    ]
    info = parse_symbol_info(raw)
    assert info.notional is not None
    assert info.notional.min_notional == Decimal("10")
    assert info.notional.apply_min_to_market is False


def test_parsed_info_works_with_validate_order() -> None:
    info = parse_symbol_info(_raw("BTCUSDT"))
    good = OrderRequest(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT_MAKER,
        quantity=Decimal("0.001"),
        price=Decimal("60000.01"),
    )
    validate_order(good, info, ref_price=Decimal("60000"))
    too_fine = OrderRequest(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT_MAKER,
        quantity=Decimal("0.000001"),
        price=Decimal("60000.01"),
    )
    with pytest.raises(DomainError) as caught:
        validate_order(too_fine, info, ref_price=Decimal("60000"))
    assert caught.value.info.code == "filter_lot_size"
