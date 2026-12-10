"""F26 A1 and A2 over REST. Hand numbers.

Spot (the F15 rig: best ask 100, best bid 99, the wallet from the rig):
- an OTO: a LIMIT BUY 0.1 @ 95 rests (9.5 USDT locked); its pending LIMIT_MAKER SELL 0.0999 @ 110
  waits for the fill. A pendingType that is not an order type is refused with a field error.
- GTD is refused on spot (Binance spot has no GTD).

Futures (the F25 live rig: book 49,990 / 50,000, taker and maker fee 0.1%, 10,000 USDT):
- a MARKET BUY 0.1 with take_profit 52,000 and stop_loss 48,000 fills at 50,000 (fee 5). On the
  fill the two closePosition orders are open; POST /api/positions/stops with a take profit of
  55,000 replaces both with one order.
"""

import asyncio
import dataclasses
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from application.f25_match_support import ScriptedStream
from application.f25_support import SYMBOLS, TABLE_A, book
from application.paper_support import Clock, book_event, make_book
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.adapters.outbound.market_data.fake_market import FakeMarkStream
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.futures_journal import SqliteFuturesJournal
from papertrading.application.futures_matching import FuturesLive
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.domain.exchange.book import OrderBook
from papertrading.domain.exchange.wallet import WalletKind, Wallets
from papertrading.main import create_app
from papertrading.services import Services

D = Decimal
SYMBOL = "BTCUSDT"
OWNER = "manual"
AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}


class NoFunding:
    async def fetch_funding_rates(self, symbol: str, start: int, end: int) -> list[Any]:
        return []

    async def fetch_mark_candles(
        self, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Any]:
        return []


@pytest.fixture
def spot(tmp_path: Path) -> Iterator[TestClient]:
    base = make_services(tmp_path / "db.sqlite")
    paper, _, _ = make_book(tmp_path / "paper.sqlite", Clock(1000))
    asyncio.run(paper.ensure_started())
    asyncio.run(paper.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")])))
    services = dataclasses.replace(
        base, paper=paper, trading=Trading(paper), wallets=WalletService(paper)
    )
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client


def test_an_oto_list_is_accepted_and_its_pending_leg_waits(spot: TestClient) -> None:
    placed = spot.post(
        "/api/orders/lists",
        json={
            "symbol": SYMBOL,
            "side": "BUY",
            "list_type": "OTO",
            "working": {"type": "LIMIT", "quantity": "0.1", "price": "95"},
            "pending": [{"type": "LIMIT_MAKER", "quantity": "0.0999", "price": "110"}],
            "tif": "GTC",
        },
    )
    assert placed.status_code == 200, placed.text
    working, pending = placed.json()
    assert (working["status"], working["order_list_id"]) == ("NEW", pending["order_list_id"])
    assert pending["status"] == "PENDING_NEW"
    assert working["locked"] == {"asset": "USDT", "amount": "9.5"}


def test_an_oto_with_a_bad_pending_type_is_refused_with_a_field_error(spot: TestClient) -> None:
    refused = spot.post(
        "/api/orders/lists",
        json={
            "symbol": SYMBOL,
            "side": "BUY",
            "list_type": "OTO",
            "working": {"type": "LIMIT", "quantity": "0.1", "price": "95"},
            "pending": [{"type": "LIMIT_MAKR", "quantity": "0.0999", "price": "110"}],
            "tif": "GTC",
        },
    )
    assert refused.status_code == 400, refused.text
    error = refused.json()["error"]
    assert error["code"] == "order_shape"
    assert "pending.type" in refused.text
    assert spot.get("/api/orders", params={"status": "open"}).json() == []


def test_gtd_is_refused_on_spot_with_a_field_error(spot: TestClient) -> None:
    refused = spot.post(
        "/api/orders",
        json={
            "symbol": SYMBOL,
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "0.1",
            "price": "95",
            "tif": "GTD",
        },
    )
    assert refused.status_code == 400, refused.text
    assert "timeInForce" in refused.text
    assert "GTC, IOC or FOK" in refused.text


async def _live_app(tmp_path: Path) -> tuple[FuturesLive, ScriptedStream, httpx.AsyncClient]:
    path = tmp_path / "db.sqlite"
    stream = ScriptedStream()
    wallets = Wallets()
    wallets.spot.credit("USDT", D("10000"))
    wallets.transfer("USDT", D("10000"), WalletKind.SPOT, WalletKind.FUTURES)
    brackets = book(TABLE_A)
    live = FuturesLive(
        SqliteFuturesJournal(Database(path)),
        lambda: _symbols(),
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
    services: Services = dataclasses.replace(make_services(path), futures=live)
    transport = httpx.ASGITransport(app=create_app(services))
    return live, stream, httpx.AsyncClient(transport=transport, base_url=BASE_URL)


async def _symbols() -> dict[str, Any]:
    return dict(SYMBOLS)


async def test_futures_attached_tp_and_sl_then_position_stops_over_rest(tmp_path: Path) -> None:
    live, stream, http = await _live_app(tmp_path)
    now = int(time.time() * 1000)
    await stream.queue.put(
        OrderBook(SYMBOL, now, ((D("49990"), D("1")),), ((D("50000"), D("0.1")),))
    )
    await live.service.watch(SYMBOL)
    await asyncio.sleep(0.05)
    async with http:
        placed = await http.post(
            "/api/orders",
            json={
                "market": "futures",
                "symbol": SYMBOL,
                "side": "BUY",
                "type": "MARKET",
                "quantity": "0.1",
                "take_profit": "52000",
                "stop_loss": "48000",
            },
        )
        open_rows = await http.get("/api/orders", params={"status": "open", "market": "futures"})
        replaced = await http.post(
            "/api/positions/stops",
            json={"symbol": SYMBOL, "position_side": "BOTH", "take_profit": "55000"},
        )
        open_after = await http.get("/api/orders", params={"status": "open", "market": "futures"})

    assert placed.status_code == 200, placed.text
    assert placed.json()[0]["status"] == "FILLED"
    assert [(r["type"], r["stop_price"], r["close_position"]) for r in open_rows.json()] == [
        ("TAKE_PROFIT_MARKET", "52000", True),
        ("STOP_MARKET", "48000", True),
    ]
    assert replaced.status_code == 200, replaced.text
    assert [(r["type"], r["stop_price"]) for r in replaced.json()] == [
        ("TAKE_PROFIT_MARKET", "55000")
    ]
    assert [r["stop_price"] for r in open_after.json()] == ["55000"]
    assert live.service.account(OWNER).wallet.balance("USDT").total == D("9995")
