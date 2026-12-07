"""F15 ticker (network): live Binance public 24h tickers, the top 20 USDT markets and trades."""

import time

import pytest

from papertrading.adapters.outbound.market_data.ccxt_ticker import CcxtBinanceTicker
from papertrading.application.tickers import TickerService

pytestmark = pytest.mark.network


async def test_live_ticker_top_twenty_and_recent_trades() -> None:
    service = TickerService(CcxtBinanceTicker(), lambda: int(time.time() * 1000))
    btc = await service.ticker("BTCUSDT")
    assert btc.last > 0
    assert btc.high is not None and btc.low is not None and btc.high >= btc.low
    assert btc.quote_volume is not None and btc.quote_volume > 0
    top = await service.top()
    assert len(top) == 20
    volumes = [t.quote_volume or 0 for t in top]
    assert volumes == sorted(volumes, reverse=True)
    assert all(t.symbol.endswith("USDT") for t in top)
    trades = await service.trades("BTCUSDT", 5)
    assert len(trades) == 5
    assert all(t.symbol == "BTCUSDT" for t in trades)
