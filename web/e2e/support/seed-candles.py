"""Writes a deterministic BTCUSDT 1h candle set into the e2e data directory, so the research
pages and backtests have stored data without any internet access.

Run from the repo root: uv run python web/e2e/support/seed-candles.py <data-dir>
"""

import math
import sys
from pathlib import Path

from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.domain.models import Candle

HOUR = 3_600_000
START = 1_767_225_600_000  # 2026-01-01T00:00:00Z
COUNT = 24 * 120  # 120 days of hourly candles


def build() -> list[Candle]:
    candles: list[Candle] = []
    close = 60_000.0
    for i in range(COUNT):
        open_ = close
        close = 60_000.0 * (1 + 0.04 * math.sin(i / 37) + 0.02 * math.sin(i / 9))
        high = max(open_, close) * 1.002
        low = min(open_, close) * 0.998
        volume = 100.0 + 10.0 * math.sin(i / 5)
        candles.append(Candle(t=START + i * HOUR, o=open_, h=high, l=low, c=close, v=volume))
    return candles


def main() -> None:
    data_dir = Path(sys.argv[1])
    ParquetCandleStore(data_dir).write("binance", "BTCUSDT", "1h", build())
    print(f"seeded {COUNT} candles into {data_dir}")


if __name__ == "__main__":
    main()
