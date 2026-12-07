"""F15 tester (REST): top-up and reset need the admin token and write ledger rows; reset cancels the
open orders first; transfer errors carry a code and a hint."""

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
LIMIT_BUY = {
    "symbol": "BTCUSDT",
    "side": "BUY",
    "type": "LIMIT",
    "quantity": "0.1",
    "price": "95",
    "tif": "GTC",
}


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


def test_top_up_needs_the_admin_token_and_writes_a_ledger_row(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    body = {"asset": "USDT", "amount": "500"}
    assert client.post("/api/wallet/top-up", json=body).status_code == 401
    wrong = {"authorization": "Bearer " + "x" * 43}
    assert client.post("/api/wallet/top-up", json=body, headers=wrong).status_code == 401
    assert {b["asset"]: b["free"] for b in client.get("/api/wallet").json()} == {"USDT": "10000"}

    topped = client.post("/api/wallet/top-up", json=body, headers=AUTH)
    assert topped.status_code == 200, topped.text
    assert {b["asset"]: b["free"] for b in topped.json()}["USDT"] == "10500"
    kinds = [row["kind"] for row in client.get("/api/wallet/ledger").json()]
    assert "top_up" in kinds


def test_reset_without_admin_is_401_and_keeps_orders(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    assert client.post("/api/orders", json=LIMIT_BUY).status_code == 200
    assert client.post("/api/wallet/reset", json={"balances": {"USDT": "1"}}).status_code == 401
    assert len(client.get("/api/orders").json()) == 1


def test_reset_cancels_open_orders_first_and_writes_ledger_rows(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    client.post("/api/orders", json=LIMIT_BUY)
    client.post("/api/orders", json={**LIMIT_BUY, "price": "94"})
    client.post(
        "/api/orders",
        json={"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quote": "50"},
    )
    before = client.get("/api/wallet/ledger").json()
    reset = client.post("/api/wallet/reset", json={"balances": {"USDT": "1000"}}, headers=AUTH)
    assert reset.status_code == 200, reset.text
    assert client.get("/api/orders").json() == []
    assert {b["asset"]: b for b in reset.json()} == {"USDT": reset.json()[0]}
    balances = {b["asset"]: (b["free"], b["locked"]) for b in reset.json()}
    assert balances == {"USDT": ("1000", "0")}

    after = client.get("/api/wallet/ledger").json()
    new_kinds = [row["kind"] for row in after[: len(after) - len(before)]]  # newest first
    assert new_kinds.count("release") >= 2, new_kinds
    assert "reset" in new_kinds


def test_transfer_errors_carry_a_code_and_a_hint(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    client.post("/api/orders", json=LIMIT_BUY)  # locks 9.5 USDT
    cases = [
        {"asset": "USDT", "amount": "9999", "from": "spot", "to": "futures"},
        {"asset": "USDT", "amount": "1", "from": "spot", "to": "spot"},
        {"asset": "USDT", "amount": "-1", "from": "spot", "to": "futures"},
        {"asset": "USDT", "amount": "0", "from": "spot", "to": "futures"},
        {"asset": "FOO", "amount": "1", "from": "spot", "to": "futures"},
    ]
    for body in cases:
        response = client.post("/api/wallet/transfer", json=body)
        assert 400 <= response.status_code < 500, (body, response.status_code)
        error = response.json()["error"]
        assert error["code"], body
        assert error["hint"], body
    first = client.post("/api/wallet/transfer", json=cases[0]).json()["error"]
    assert first["code"] == "insufficient_balance"
    assert client.get("/api/wallet").json()[0]["locked"] == "9.5"
