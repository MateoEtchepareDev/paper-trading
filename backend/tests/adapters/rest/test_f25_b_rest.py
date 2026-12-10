"""F25 phase B over REST: live futures settings with a MARK trigger, a futures order, the futures
positions, a resting order cancelled by id, and field errors. Hand numbers: the owner holds 10,000
USDT in the futures wallet. The book's ask is 50,000 for 0.1, so a market buy of 0.1 fills in full
at 50,000 with a taker fee of 0.1% (5.00). At 20x isolated the margin is 0.1 x 50,000 / 20 = 250,
and the liquidation price is 47,690.76 (the same as the phase A and B tests). The unrealised P&L at
the mark 50,000 is 0."""

import asyncio
import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from application.f25_match_support import ScriptedStream
from application.f25_support import SYMBOLS, TABLE_A, book
from rest_support import BASE_URL, make_services

from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.ports import MarkUpdate
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import WalletKind, Wallets
from papertrading.main import create_app

D = Decimal
SYMBOL = "BTCUSDT"
OWNER = "manual"


class NoFunding:
    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[Any]:
        return []

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Any]:
        return []


async def _symbols() -> dict[str, SymbolInfo]:
    return dict(SYMBOLS)


async def _live_app(tmp_path: Path) -> tuple[FuturesLive, ScriptedStream, httpx.AsyncClient]:
    path = tmp_path / "db.sqlite"
    stream = ScriptedStream()
    wallets = Wallets()
    wallets.spot.credit("USDT", D("10000"))
    wallets.transfer("USDT", D("10000"), WalletKind.SPOT, WalletKind.FUTURES)
    brackets = book(TABLE_A)
    live = FuturesLive(
        SqliteFuturesJournal(Database(path)),
        _symbols,
        lambda: brackets,
        lambda: stream,
        FakeMarkStream([]),
        NoFunding(),
        wallets,
        lambda: int(time.time() * 1000),
    )
    await live.start()
    live.service.attach(OWNER)
    live.service.fund(OWNER, D("10000"))
    services = replace(make_services(path), futures=live)
    transport = httpx.ASGITransport(app=create_app(services))
    return live, stream, httpx.AsyncClient(transport=transport, base_url=BASE_URL)


async def _book(live: FuturesLive, stream: ScriptedStream) -> None:
    now = int(time.time() * 1000)
    bids = ((D("49990"), D("1")),)
    asks = ((D("50000"), D("0.1")),)
    await stream.queue.put(OrderBook(SYMBOL, now, bids, asks))
    await live.service.watch(SYMBOL)
    await asyncio.sleep(0.05)


async def test_rest_live_futures_settings_order_and_positions(tmp_path: Path) -> None:
    live, stream, http = await _live_app(tmp_path)
    await _book(live, stream)
    async with http:
        mode = await http.put(
            f"/api/futures/live/{SYMBOL}",
            json={"leverage": 20, "trigger_price_type": "MARK"},
        )
        placed = await http.post(
            "/api/orders",
            json={
                "market": "futures",
                "symbol": SYMBOL,
                "side": "BUY",
                "type": "MARKET",
                "quantity": "0.1",
            },
        )
        live.service.on_mark(MarkUpdate(SYMBOL, D("50000"), D("0"), int(time.time() * 1000)))
        positions = await http.get("/api/positions", params={"market": "futures"})

    assert mode.status_code == 200, mode.text
    assert mode.json() == {
        "symbol": SYMBOL,
        "leverage": 20,
        "margin_mode": "ISOLATED",
        "position_mode": "ONE_WAY",
        "trigger_price_type": "MARK",
        # Flat when set: notional 0, so the first table bracket (0 to 50,000) allows 125x.
        "bracket_max_leverage": 125,
        "notional": "0",
    }
    assert placed.status_code == 200, placed.text
    [order] = placed.json()
    assert order["status"] == "FILLED"
    assert order["executed_qty"] == "0.1"

    assert positions.status_code == 200, positions.text
    [row] = positions.json()
    assert row["symbol"] == SYMBOL
    assert row["size"] == "0.1"
    assert row["entry_price"] == "50000"
    assert row["mark_price"] == "50000"
    assert row["margin"] == "250"
    assert row["leverage"] == 20
    assert row["unrealized_usdt"] == "0"
    assert abs(D(row["liquidation_price"]) - D("47690.76")) < D("0.01")


async def test_rest_futures_limit_order_is_cancelled_by_id(tmp_path: Path) -> None:
    live, stream, http = await _live_app(tmp_path)
    await _book(live, stream)
    async with http:
        placed = await http.post(
            "/api/orders",
            json={
                "market": "futures",
                "symbol": SYMBOL,
                "side": "BUY",
                "type": "LIMIT",
                "quantity": "0.1",
                "price": "40000",
                "tif": "GTC",
            },
        )
        order_id = placed.json()[0]["order_id"]
        listed = await http.get("/api/orders", params={"market": "futures"})
        cancelled = await http.delete(f"/api/orders/{order_id}", params={"market": "futures"})

    assert placed.status_code == 200, placed.text
    assert [o["order_id"] for o in listed.json()] == [order_id]
    assert cancelled.status_code == 200, cancelled.text
    [canceled] = cancelled.json()["canceled"]
    assert canceled["status"] == "CANCELED"


async def test_rest_futures_field_errors_name_the_field(tmp_path: Path) -> None:
    live, stream, http = await _live_app(tmp_path)
    await _book(live, stream)
    async with http:
        quote = await http.post(
            "/api/orders",
            json={"market": "futures", "symbol": SYMBOL, "side": "BUY", "quote": "100"},
        )
        no_qty = await http.post(
            "/api/orders",
            json={"market": "futures", "symbol": SYMBOL, "side": "BUY", "type": "MARKET"},
        )
        market = await http.get("/api/positions", params={"market": "options"})
        bad_mode = await http.put(f"/api/futures/live/{SYMBOL}", json={"margin_mode": "PORTFOLIO"})

    assert 400 <= quote.status_code < 500
    assert "quote" in quote.text
    assert 400 <= no_qty.status_code < 500
    assert "quantity" in no_qty.text
    assert 400 <= market.status_code < 500
    assert "market" in market.text
    assert 400 <= bad_mode.status_code < 500
    assert "margin_mode" in bad_mode.text
