"""F30 tester (network): the recorded 1,000-candle BTCUSDT 1h fixture (downloaded once from Binance
through ccxt, public endpoints, then read from disk) and a warm briefing for three real symbols.

Run with `uv run pytest -m network -q backend/tests/network/test_f30_tester_network.py -s` to see
the timings."""

import json
import time
from decimal import Decimal
from pathlib import Path

import pytest

from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.market_data.ccxt_stream import CcxtBinanceStream
from papertrading.adapters.outbound.market_data.ccxt_ticker import CcxtBinanceTicker
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.briefing import BriefingService
from papertrading.application.paper_book import PaperBook
from papertrading.application.tickers import TickerService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.models import Candle

pytestmark = pytest.mark.network

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "btcusdt_1h_1000.json"
HOUR_MS = 3_600_000
COUNT = 1_000


def _rows(candles: list[Candle]) -> list[dict[str, object]]:
    return [
        {"t": c.t, "o": str(c.o), "h": str(c.h), "l": str(c.l), "c": str(c.c), "v": str(c.v)}
        for c in candles
    ]


async def test_download_the_btcusdt_1h_fixture_once() -> None:
    if FIXTURE.exists():
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        assert len(data["candles"]) == COUNT
        return
    source = CcxtBinanceSource()
    try:
        now = await source.now()
        end = now - now % HOUR_MS
        start = end - COUNT * HOUR_MS
        candles = await source.fetch_candles("BTCUSDT", "1h", start, end)
    finally:
        await source.close()
    assert len(candles) == COUNT, f"got {len(candles)} closed candles"
    assert all(c.t + HOUR_MS <= now for c in candles)
    assert [c.t for c in candles] == [start + i * HOUR_MS for i in range(COUNT)]
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "symbol": "BTCUSDT",
        "timeframe": "1h",
        "source": "Binance spot public OHLCV via ccxt",
        "downloaded_at_ms": now,
        "note": "closed candles only; prices and volumes are strings of the floats read by ccxt",
        "candles": _rows(candles),
    }
    FIXTURE.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")


async def test_three_real_symbols_warm_under_three_seconds(tmp_path: Path) -> None:
    def clock() -> int:
        return int(time.time() * 1000)

    source = CcxtBinanceSource()
    symbols = await source.fetch_symbols()
    fees = await source.fetch_fees()

    async def catalog() -> tuple[dict[str, object], dict[str, object]]:
        return symbols, fees  # type: ignore[return-value]

    book = PaperBook(
        SqliteTradingStore(Database(tmp_path / "paper.sqlite")),
        CcxtBinanceStream,
        catalog,  # type: ignore[arg-type]
        clock,
        {"USDT": Decimal("10000")},
    )
    ticker = CcxtBinanceTicker()
    trading = Trading(book, TickerService(ticker, clock, source))
    service = BriefingService(trading, WalletService(book), clock)
    names = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    try:
        started = time.perf_counter()
        await service.briefing(names, "15m", True)
        cold = time.perf_counter() - started

        started = time.perf_counter()
        result = await service.briefing(names, "15m", True)
        warm = time.perf_counter() - started
        print(f"\n3 symbols: cold {cold:.2f} s, warm {warm:.2f} s")
        text = result.briefing.text
        print(text + f"\n[{len(text)} chars]")
        assert result.symbols == tuple(names)
        assert "not available yet" not in text
        assert warm < 3.0
    finally:
        await service.close()
        await book.close()
        await ticker.close()
        await source.close()
