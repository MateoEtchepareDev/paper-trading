"""F16 AC8 (network): a strategy that buys 15 USDT on its first closed candle and sells on its
second runs live on BTCUSDT 1m against real Binance prices and a real sandbox process.

Both orders must fill on the live book, and the run must stop cleanly. The test takes about two
minutes; the feature must finish it in under four.
"""

import asyncio
import socket
import sys
import time
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio

from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.market_data.ccxt_stream import CcxtBinanceStream
from papertrading.adapters.outbound.sandbox.session import SandboxPortAdapter
from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.adapters.outbound.storage.symbol_store import JsonSymbolInfoStore
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.live_control import LiveControl, StartRequest
from papertrading.application.market_data import MarketDataService
from papertrading.application.paper_book import Catalog, PaperBook
from papertrading.domain.models import OrderSource
from pt_protocol.address import parse_address

pytestmark = pytest.mark.network

DEADLINE_S = 230.0
CODE = """from pt_sdk import Context, Strategy


class BuyThenSell(Strategy):
    params = {}  # noqa: RUF012 - plain dict defaults are the documented format
    warmup = 0

    def on_candle(self, ctx: Context) -> None:
        self.calls = getattr(self, "calls", 0) + 1
        if self.calls == 1:
            ctx.buy(quote=15)
        elif self.calls == 2:
            ctx.sell(percent=100)
"""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest_asyncio.fixture
async def sandbox_address() -> AsyncIterator[str]:
    port = free_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pt_sandbox", "--listen", f"tcp:127.0.0.1:{port}"
    )
    try:
        for _ in range(200):
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.05)
                continue
            writer.close()
            break
        yield f"tcp:127.0.0.1:{port}"
    finally:
        process.terminate()
        await process.wait()


async def test_buy_15_then_sell_runs_live_on_btcusdt_1m(
    tmp_path: Path, sandbox_address: str
) -> None:
    started = time.monotonic()
    clock = lambda: int(time.time() * 1000)  # noqa: E731 - the real wall clock
    source = CcxtBinanceSource()
    market = MarketDataService(
        source, ParquetCandleStore(tmp_path), JsonSymbolInfoStore(tmp_path), clock=clock
    )
    db = Database(tmp_path / "db.sqlite")

    async def catalog() -> Catalog:
        return await market.symbols(), await market.fees()

    paper = PaperBook(
        SqliteTradingStore(db),
        CcxtBinanceStream,
        catalog,
        clock,
        {"USDT": Decimal("100")},
    )
    sandbox = SandboxPortAdapter(parse_address(sandbox_address))
    live = LiveControl(paper, SqliteLiveStore(db), sandbox, source, None, clock, 3)
    try:
        view = await live.start(
            StartRequest(symbol="BTCUSDT", timeframe="1m", quote=Decimal("100"), code=CODE)
        )
        run_id = view.record.config.run_id
        live.start_background()
        tops: list[tuple[int, Decimal | None, Decimal | None]] = []
        fills: list[object] = []
        while time.monotonic() - started < DEADLINE_S:
            book = paper.live.latest_book(view.record.config.symbol)
            if book is not None:
                tops.append((int(time.time() * 1000), book.best_bid(), book.best_ask()))
            view = await live.view(run_id)
            fills = list(view.fills)
            if len(fills) >= 2:
                break
            await asyncio.sleep(1.0)
        assert len(fills) == 2, f"only {len(fills)} fills; events: {view.events}"
        buy, sell = view.fills[0], view.fills[1]
        assert buy.side.value == "BUY"
        assert sell.side.value == "SELL"
        assert Decimal("14") <= buy.quote_qty <= Decimal("15.5")
        assert all(
            o.source is OrderSource.STRATEGY and o.source_id == run_id
            for o in view.record.state.account.orders
        )
        for fill in (buy, sell):
            before = [t for t in tops if t[0] <= fill.time] or tops[:1]
            _, bid, ask = before[-1]
            print(
                f"AC8 fill {fill.side.value} time={fill.time} price={fill.price} "
                f"qty={fill.qty} quote={fill.price * fill.qty} "
                f"best_bid={bid} best_ask={ask}"
            )
        stopped = await live.stop(run_id, False)
        assert stopped.view.record.state.status == "stopped"
        assert stopped.view.open_orders == []
        assert time.monotonic() - started < 240
    finally:
        await live.close()
        await paper.close()
