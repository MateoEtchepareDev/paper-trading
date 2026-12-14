"""R-F5: the live futures stream carries the USDⓈ-M book, not the spot book. Spot and the
perpetual usually differ by a few basis points or more, so each stream's best bid is checked
against its own market's REST book ticker, fetched right after."""

import asyncio
import json
import urllib.request
from decimal import Decimal

import pytest

from papertrading.adapters.outbound.market_data.ccxt_stream import CcxtBinanceStream, usdm_stream
from papertrading.domain.exchange.book import OrderBook

pytestmark = pytest.mark.network

SYMBOL = "BTCUSDT"


async def _first_book(stream: CcxtBinanceStream) -> OrderBook:
    await stream.subscribe(SYMBOL)
    try:
        async with asyncio.timeout(30):
            async for event in stream.events():
                if isinstance(event, OrderBook) and event.bids:
                    return event
    finally:
        await stream.close()
    raise AssertionError("no book")


def _rest_bid(url: str) -> Decimal:
    with urllib.request.urlopen(url, timeout=10) as r:
        return Decimal(json.loads(r.read())["bidPrice"])


def test_the_futures_stream_matches_the_usdm_book_and_not_spot() -> None:
    fut = asyncio.run(_first_book(usdm_stream())).best_bid()
    fut_rest = _rest_bid(f"https://fapi.binance.com/fapi/v1/ticker/bookTicker?symbol={SYMBOL}")
    spot = asyncio.run(_first_book(CcxtBinanceStream())).best_bid()
    spot_rest = _rest_bid(f"https://api.binance.com/api/v3/ticker/bookTicker?symbol={SYMBOL}")
    assert fut is not None and spot is not None
    # Each stream sits within 0.05% of its own market (a few seconds pass between the reads).
    assert abs(fut / fut_rest - 1) < Decimal("0.0005")
    assert abs(spot / spot_rest - 1) < Decimal("0.0005")
    # Futures prices come on the futures tick (0.1 for BTCUSDT); spot uses 0.01.
    assert fut % Decimal("0.1") == 0
