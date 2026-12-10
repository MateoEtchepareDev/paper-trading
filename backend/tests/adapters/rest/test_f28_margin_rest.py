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
