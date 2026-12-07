import time
from pathlib import Path

import pytest

from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.adapters.outbound.storage.symbol_store import JsonSymbolInfoStore
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS

pytestmark = pytest.mark.network

HOUR = TIMEFRAME_MS["1h"]
DAY = 24 * HOUR


async def test_real_btcusdt_hourly_download_for_three_days(tmp_path: Path) -> None:
    source = CcxtBinanceSource()
    service = MarketDataService(
        source,
        ParquetCandleStore(tmp_path),
        JsonSymbolInfoStore(tmp_path),
        clock=lambda: int(time.time() * 1000),
    )
    now = await source.now()
    end = now - now % HOUR - 7 * DAY
    start = end - 3 * DAY

    report = await service.download("BTCUSDT", "1h", start, end)
    assert report.downloaded == 72
    assert report.gaps == []
    assert report.warnings == []

    first = service.load("BTCUSDT", "1h", start, end)
    second = service.load("BTCUSDT", "1h", start, end)
    assert len(first.candles) == 72
    assert first.fingerprint == second.fingerprint
    assert "BTCUSDT" in await service.symbols()
