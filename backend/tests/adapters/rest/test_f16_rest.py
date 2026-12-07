"""F16 REST routes: /api/live (start, list, get, stop) and the admin run limit.

Without closed candles a start is refused with no_market_data, and unknown runs are 404s."""

import asyncio
import dataclasses
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from application.paper_support import Clock, book_event, make_book
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.live_store import SqliteLiveStore
from papertrading.application.live_control import LiveControl
from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.main import create_app
from papertrading.services import Services

AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}


class NoCandles:
    async def fetch_candles(self, symbol: str, timeframe: str, start: int, end: int) -> list[Any]:
        return []


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[tuple[TestClient, Services]]:
    base = make_services(tmp_path / "db.sqlite")
    book, _, _ = make_book(tmp_path / "paper.sqlite", Clock(1000), initial={"USDT": Decimal("500")})
    asyncio.run(book.ensure_started())
    asyncio.run(book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")])))
    live = LiveControl(
        book,
        SqliteLiveStore(Database(tmp_path / "live.sqlite")),
        base.sandbox,
        NoCandles(),  # pyright: ignore[reportArgumentType]
        None,
        Clock(1000),
        3,
    )
    services = dataclasses.replace(
        base, paper=book, trading=Trading(book), wallets=WalletService(book), live=live
    )
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client, services


def test_list_is_empty_and_unknown_run_is_404(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    assert client.get("/api/live").json() == []
    missing = client.get("/api/live/L-nope")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "live_not_found"


def test_start_without_candles_is_refused_with_a_hint(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    body = {"symbol": "BTCUSDT", "timeframe": "1m", "quote": "100", "code": "x = 1"}
    refused = client.post("/api/live", json=body)
    assert refused.status_code >= 400
    error = refused.json()["error"]
    assert error["code"] == "no_market_data"
    assert error["hint"]


def test_start_needs_exactly_one_of_strategy_or_code(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    body = {"symbol": "BTCUSDT", "timeframe": "1m", "quote": "100"}
    refused = client.post("/api/live", json=body)
    assert refused.status_code == 400


def test_run_limit_is_admin_only_and_bounded(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    assert client.put("/api/settings/live-limit", json={"max_live_runs": 2}).status_code in (
        401,
        403,
    )
    changed = client.put("/api/settings/live-limit", json={"max_live_runs": 2}, headers=AUTH)
    assert changed.status_code == 200
    assert changed.json() == {"max_live_runs": 2}
    assert (
        client.put("/api/settings/live-limit", json={"max_live_runs": 0}, headers=AUTH).status_code
        == 400
    )


def test_stop_unknown_run_is_404(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    assert client.post("/api/live/L-nope/stop", json={"close": False}).status_code == 404
