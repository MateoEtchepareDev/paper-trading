"""F15 REST: orders, fills, positions, wallets and markets (AC5, AC6). Top-up and reset need the
admin token; the source of a REST order is manual."""

import asyncio
import dataclasses
from collections.abc import Iterator
from pathlib import Path

import pytest
from application.paper_support import Clock, book_event, make_book
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

from papertrading.application.trading import Trading
from papertrading.application.wallets import WalletService
from papertrading.main import create_app
from papertrading.services import Services

AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[tuple[TestClient, Services]]:
    base = make_services(tmp_path / "db.sqlite")
    book, _, _ = make_book(tmp_path / "paper.sqlite", Clock(1000))
    asyncio.run(book.ensure_started())
    asyncio.run(book.live.handle(book_event(1000, asks=[("100", "1")], bids=[("99", "1")])))
    services = dataclasses.replace(
        base, paper=book, trading=Trading(book), wallets=WalletService(book)
    )
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client, services


def test_a_manual_limit_order_rests_and_is_listed_with_its_lock(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    placed = client.post(
        "/api/orders",
        json={
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "0.1",
            "price": "95",
            "tif": "GTC",
        },
    )
    assert placed.status_code == 200, placed.text
    (order,) = placed.json()
    assert order["source"] == "manual"
    assert order["status"] == "NEW"
    assert order["locked"] == {"asset": "USDT", "amount": "9.5"}
    listed = client.get("/api/orders", params={"status": "open"}).json()
    assert [o["order_id"] for o in listed] == [order["order_id"]]


def test_a_market_buy_fills_and_shows_in_fills_positions_and_wallet(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    placed = client.post(
        "/api/orders",
        json={"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quote": "50"},
    )
    (order,) = placed.json()
    assert order["status"] == "FILLED"
    fills = client.get("/api/fills").json()
    assert [(f["price"], f["qty"]) for f in fills] == [("100", "0.5")]
    positions_response = client.get("/api/positions")
    assert positions_response.status_code == 200, positions_response.text
    positions = positions_response.json()
    assert positions[0]["asset"] == "BTC"
    assert positions[0]["quantity"] == "0.4995"
    wallet = {b["asset"]: b for b in client.get("/api/wallet").json()}
    assert wallet["USDT"]["free"] == "9950"
    ledger = client.get("/api/wallet/ledger").json()
    assert {row["kind"] for row in ledger} >= {"trade", "fee"}


def test_cancel_one_and_all_release_the_funds(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    for price in ("90", "91"):
        client.post(
            "/api/orders",
            json={
                "symbol": "BTCUSDT",
                "side": "BUY",
                "type": "LIMIT",
                "quantity": "0.1",
                "price": price,
                "tif": "GTC",
            },
        )
    one = client.delete("/api/orders/1").json()
    assert [o["order_id"] for o in one["canceled"]] == [1]
    assert one["released"] == {"USDT": "9"}
    everything = client.delete("/api/orders").json()
    assert [o["order_id"] for o in everything["canceled"]] == [2]
    assert client.get("/api/orders").json() == []


def test_a_sized_out_order_is_400_with_binance_style_code(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    response = client.post(
        "/api/orders",
        json={
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "101",
            "price": "100",
            "tif": "GTC",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "insufficient_balance"


def test_transfer_is_open_to_any_caller_and_top_up_needs_the_admin_token(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    moved = client.post(
        "/api/wallet/transfer",
        json={"asset": "USDT", "amount": "100", "from": "spot", "to": "futures"},
    )
    assert moved.status_code == 200, moved.text
    assert {b["asset"]: b["free"] for b in moved.json()["futures"]} == {"USDT": "100"}
    assert (
        client.post("/api/wallet/top-up", json={"asset": "USDT", "amount": "5"}).status_code == 401
    )
    topped = client.post(
        "/api/wallet/top-up", json={"asset": "USDT", "amount": "500"}, headers=AUTH
    )
    assert topped.status_code == 200
    assert {b["asset"]: b["free"] for b in topped.json()}["USDT"] == "10400"


def test_reset_cancels_open_orders_and_needs_the_admin_token(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    client.post(
        "/api/orders",
        json={
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "0.1",
            "price": "95",
            "tif": "GTC",
        },
    )
    assert client.post("/api/wallet/reset", json={}).status_code == 401
    reset = client.post("/api/wallet/reset", json={"balances": {"USDT": "1000"}}, headers=AUTH)
    assert reset.status_code == 200
    assert {b["asset"]: b["free"] for b in reset.json()} == {"USDT": "1000"}
    assert client.get("/api/orders").json() == []
    kinds = {row["kind"] for row in client.get("/api/wallet/ledger").json()}
    assert "reset" in kinds


def test_markets_show_filters_and_the_top_of_book(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    listed = client.get("/api/markets").json()
    assert "BTCUSDT" in listed
    market = client.get("/api/markets/BTCUSDT").json()
    assert market["bids"][0] == ["99", "1"]
    assert market["asks"][0] == ["100", "1"]
    assert market["taker_fee"] == "0.001"
