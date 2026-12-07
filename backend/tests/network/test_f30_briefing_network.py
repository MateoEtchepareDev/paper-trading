"""F30 briefing (network): a real BTCUSDT 15m briefing from Binance candles, the 24h ticker and the
live book stream. Run with `uv run pytest -m network backend/tests/network -k briefing -s` to see
the text."""

import time
from decimal import Decimal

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

pytestmark = pytest.mark.network


async def test_live_briefing_for_btcusdt_15m(tmp_path) -> None:  # type: ignore[no-untyped-def]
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
    try:
        started = time.perf_counter()
        await service.briefing(["BTCUSDT"], "15m", True)
        cold = time.perf_counter() - started
        started = time.perf_counter()
        result = await service.briefing(["BTCUSDT"], "15m", True)
        warm = time.perf_counter() - started
        print(f"\n1 symbol: cold {cold:.2f} s, warm {warm:.2f} s")
        assert warm < 1.5
        text = result.briefing.text
        print("\n" + text + f"\n[{len(text)} chars]")
        lines = text.splitlines()
        assert lines[0].startswith("BRIEFING")
        assert any(line.startswith("Trend") for line in lines)
        assert any(line.startswith("Momentum RSI14") for line in lines)
        assert any(line.startswith("Last 12 x 15m closes") for line in lines)
        assert len(text) <= 2500 * 3.6
        assert result.briefing.data["values"]
        book_line = next(line for line in lines if line.startswith("Book"))
        if "top 10: " in book_line and "thin" not in book_line:
            ratio = float(book_line.split("top 10: ")[1].split(" ")[0])
            if ratio > 20:
                state = await trading.book_state("BTCUSDT", 20, 0.1, clock())
                assert state.book is not None
                bids, asks = state.book.bids[:10], state.book.asks[:10]
                print(
                    f"ratio {ratio}: bids {len(state.book.bids)} levels, top 10 sum "
                    f"{sum(q for _, q in bids)}; asks {len(state.book.asks)} levels, top 10 "
                    f"sum {sum(q for _, q in asks)}"
                )
    finally:
        await service.close()
        await book.close()
        await source.close()
        await ticker.close()
