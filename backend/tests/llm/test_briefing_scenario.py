"""F30 AC7: the local LLM reads the market briefing through MCP and answers from it.

Run with: uv run pytest -m llm -q -s backend/tests/llm/test_briefing_scenario.py
The transcript is written to backend/tests/llm/last_run.log. The expected trend and RSI come from
the same briefing service, run in-process on Binance right after the model answers. The 15m RSI
and the 1h trend use closed candles, so they do not move within one candle.
"""

import time
from decimal import Decimal
from pathlib import Path

import pytest

from llm.harness import run_once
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

pytestmark = [pytest.mark.llm, pytest.mark.network]

PROMPT = (
    "Give me a briefing on BTCUSDT and tell me if the 1h trend is up, down or flat, and the RSI "
    "on 15m."
)
ATTEMPTS = 3


async def expected_values(tmp_path: Path) -> tuple[str, str]:
    """The 1h trend and the 15m RSI from the briefing service, on live Binance candles."""

    def clock() -> int:
        return int(time.time() * 1000)

    source = CcxtBinanceSource()
    symbols = await source.fetch_symbols()
    fees = await source.fetch_fees()

    async def catalog() -> tuple[dict[str, object], dict[str, object]]:
        return symbols, fees  # type: ignore[return-value]

    book = PaperBook(
        SqliteTradingStore(Database(tmp_path / "expected.sqlite")),
        CcxtBinanceStream,
        catalog,  # type: ignore[arg-type]
        clock,
        {"USDT": Decimal("10000")},
    )
    trading = Trading(book, TickerService(CcxtBinanceTicker(), clock, source))
    service = BriefingService(trading, WalletService(book), clock)
    try:
        values = (await service.briefing(["BTCUSDT"], "15m", False)).briefing.data["values"]
    finally:
        await service.close()
        await book.close()
    assert isinstance(values, dict)
    trend = values["trend"]
    momentum = values["momentum"]
    assert isinstance(trend, dict) and isinstance(momentum, dict)
    return str(trend["1h"]), str(momentum["rsi14_15m"])


async def test_answer_matches_the_briefing_trend_and_rsi(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    failures: list[str] = []
    for attempt in range(1, ATTEMPTS + 1):
        run = await run_once(PROMPT, data_dir)
        if not any("get_briefing" in line for line in run.transcript):
            failures.append(f"attempt {attempt}: no get_briefing call")
            continue
        trend, rsi = await expected_values(tmp_path)
        found: list[str] = []
        if trend not in run.answer.lower():
            found.append(f"expected 1h trend {trend!r}")
        if rsi not in run.answer:
            found.append(f"expected 15m RSI {rsi}")
        if not found:
            return
        failures.append(f"attempt {attempt}: {'; '.join(found)} in: {run.answer[:300]}")
    pytest.fail("\n".join(failures))
