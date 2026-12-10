"""F28 phase A: the margin REST routes over the wired app. 1 USDT moves into the margin account.
A 1,000 borrow on that 1 USDT gives level (1 + 1,000) / 1,000 = 1.001, under the margin call of
1.3, so it is refused. A repay with nothing owed is refused."""

import asyncio
import dataclasses
from collections.abc import Iterator
from pathlib import Path

import pytest
from application.paper_support import Clock, make_book
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.margin import MarginService
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.main import create_app
from papertrading.services import Services


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[TestClient]:
    base = make_services(tmp_path / "db.sqlite")
    db = Database(tmp_path / "paper.sqlite")
    book, _, _ = make_book(tmp_path / "paper.sqlite", Clock(1000), db=db)
    asyncio.run(book.ensure_started())
    margin = MarginService(
        SqliteMarginJournal(db),
        book,
        db.transaction,
        default_margin_rules,
        lambda asset: None,
        lambda: 1_700_000_000_000,
    )
    services: Services = dataclasses.replace(base, paper=book, margin=margin)
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client


def test_margin_routes_move_borrow_and_refuse(rig: TestClient) -> None:
    view = rig.get("/api/margin")
    assert view.status_code == 200, view.text
    assert view.json() == {"owner": "cross", "open": False, "mode": "CROSS"}

    moved = rig.post(
        "/api/margin/transfer", json={"asset": "usdt", "amount": "1", "to_margin": True}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["collateral"] == {"USDT": "1"}

    refused = rig.post("/api/margin/borrow", json={"asset": "USDT", "amount": "1000"})
    assert refused.status_code >= 400
    assert refused.json()["error"]["code"] == "margin_level_too_low"

    nothing = rig.post("/api/margin/repay", json={"asset": "USDT", "amount": "1"})
    assert nothing.status_code >= 400
    assert nothing.json()["error"]["code"] == "margin_not_borrowed"


def test_margin_view_has_bad_debt_and_max_borrowable(rig: TestClient) -> None:
    # 1 USDT in, no debt, no price for any asset: the bound in USDT is 1 / 0.3 = 3.33333333...,
    # rounded down to 8 places. Bad debt is 0 before any liquidation.
    rig.post("/api/margin/transfer", json={"asset": "USDT", "amount": "1", "to_margin": True})
    view = rig.get("/api/margin").json()
    assert view["bad_debt"] == "0"
    assert view["max_borrowable"] == {"USDT": "3.33333333"}


def test_isolated_margin_routes_take_mode_and_symbol(rig: TestClient) -> None:
    # 100 USDT in the BTCUSDT account: the bound in USDT is 100 / (1.2 - 1) = 500. No BTC price
    # in this rig, so BTC has no bound (null). The cross account stays closed.
    moved = rig.post(
        "/api/margin/transfer",
        json={
            "asset": "USDT",
            "amount": "100",
            "to_margin": True,
            "mode": "ISOLATED",
            "symbol": "btcusdt",
        },
    )
    assert moved.status_code == 200, moved.text
    view = rig.get("/api/margin", params={"mode": "ISOLATED", "symbol": "BTCUSDT"}).json()
    assert view["owner"] == "isolated:BTCUSDT"
    assert view["collateral"] == {"USDT": "100"}
    assert view["max_borrowable"] == {"BTC": None, "USDT": "500"}
    assert rig.get("/api/margin").json() == {"owner": "cross", "open": False, "mode": "CROSS"}


def test_margin_refuses_nan_and_infinity_amounts(rig: TestClient) -> None:
    for amount in ("NaN", "Infinity", "-Infinity", "0", "-1", "ten"):
        refused = rig.post(
            "/api/margin/transfer", json={"asset": "USDT", "amount": amount, "to_margin": True}
        )
        assert refused.status_code == 400, amount
        assert "'amount'" in refused.json()["error"]["message"], amount
    assert rig.get("/api/margin").json()["owner"] == "cross"


def test_repay_over_rest_clears_the_loan(rig: TestClient) -> None:
    # 1 USDT in; borrow 1: collateral 2, debt 1, level 2. Repay 1: debt 0, collateral 1.
    rig.post("/api/margin/transfer", json={"asset": "USDT", "amount": "1", "to_margin": True})
    borrowed = rig.post("/api/margin/borrow", json={"asset": "USDT", "amount": "1"})
    assert borrowed.status_code == 200, borrowed.text
    assert borrowed.json()["level"] == "2"
    repaid = rig.post("/api/margin/repay", json={"asset": "USDT", "amount": "1"})
    assert repaid.status_code == 200, repaid.text
    assert repaid.json()["loans"] == {}
    assert repaid.json()["collateral"] == {"USDT": "1"}
