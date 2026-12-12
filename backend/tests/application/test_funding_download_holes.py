"""R-F4: stored funding points are 8 h apart on a 1 h bucket. A second download of the same
period must not see every gap between points as a hole and fetch it again."""

from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.application.market_data import MarketDataService
from papertrading.domain.engine.settings import FundingPoint

H = 3_600_000
T0 = 1_700_000_000_000 - 1_700_000_000_000 % (8 * H)
END = T0 + 300 * 8 * H


class CountingFunding:
    exchange = "fakeusdm"

    def __init__(self) -> None:
        self.calls = 0

    async def now(self) -> int:
        return END + 10 * H

    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[FundingPoint]:
        self.calls += 1
        first = max(T0, start + (-start) % (8 * H))
        return [FundingPoint(t, Decimal("0.0001")) for t in range(first, min(end, END), 8 * H)]


@pytest.mark.asyncio
async def test_second_funding_download_does_not_refetch_the_gaps(tmp_path: Path) -> None:
    source = CountingFunding()
    market = MarketDataService(
        cast(Any, None),
        ParquetCandleStore(tmp_path),
        cast(Any, None),
        lambda: END,
        futures=cast(Any, source),
    )
    first = await market.download_funding("BTCUSDT", T0 - 100 * H, END)
    assert first.downloaded == 300
    calls = source.calls
    second = await market.download_funding("BTCUSDT", T0 - 100 * H, END)
    assert second.downloaded == 0
    assert source.calls - calls <= 2  # before the first point and after the last, at most
    points, _ = market.load_funding("BTCUSDT", T0, END)
    assert len(points) == 300
