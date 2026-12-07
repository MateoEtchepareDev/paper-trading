"""F30 REST: GET /api/briefing returns the same text and values as the MCP tool, and bad input
gives the codes with hints."""

import dataclasses
from collections.abc import Iterator
from pathlib import Path

import pytest
from application.briefing_support import NOW, FakeMarket, store
from application.paper_support import Clock, book_event, make_book
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.application.briefing import BriefingService
from papertrading.application.tickers import TickerService
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.main import create_app
from papertrading.services import Services


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[TestClient]:
    import asyncio

    base = make_services(tmp_path / "db.sqlite")
    clock = Clock(NOW)
    book, _, _ = make_book(tmp_path / "paper.sqlite", clock)
    asyncio.run(book.ensure_started())
    asyncio.run(
        book.live.handle(book_event(NOW, asks=[("61842.50", "2")], bids=[("61842.00", "3")]))
    )
    market = FakeMarket(store())
    trading = Trading(book, TickerService(market, clock.__call__, market))
    wallets = WalletService(book)
    services: Services = dataclasses.replace(
        base,
        paper=book,
        trading=trading,
        wallets=wallets,
        briefing=BriefingService(trading, wallets, clock.__call__, 0.05),
    )
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client


def test_briefing_route_returns_the_text_and_values(rig: TestClient) -> None:
    response = rig.get("/api/briefing", params={"symbols": "BTCUSDT", "timeframe": "15m"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"].startswith("BRIEFING")
    assert body["chars"] == len(body["text"])
    assert body["values"]["market"]["last"] == "61,842.10"


def test_briefing_route_gives_codes_and_hints(rig: TestClient) -> None:
    response = rig.get("/api/briefing", params={"symbols": "NOPEUSDT"})
    assert response.status_code >= 400
    assert "unknown_symbol" in response.text
    bad = rig.get("/api/briefing", params={"symbols": "BTCUSDT", "max_tokens": "10"})
    assert bad.status_code >= 400 and "invalid_request" in bad.text
