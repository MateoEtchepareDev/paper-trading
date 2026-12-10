"""F28 phase A (live ticker): the periodic tick on a real SQLite journal. Hand numbers: cross 3x
(margin call 1.3, liquidation 1.1), hourly rate 0.01%, fee 2%. The account holds 2 BTC and
borrows 60,000 USDT at T0 (the borrowed USDT sits in the account, as the service books it).
Hours are charged per started hour: 2.5 h is 3 hours (18 USDT), 3.5 h is 4 hours (24 USDT)."""

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.margin import MarginService, MarginSpec
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin import HOUR_MS
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.exchange.wallet import Wallets
from papertrading.domain.live.events import FeedDraft

D = Decimal
T0 = 1_700_000_000_000
CROSS = MarginSpec(MarginMode.CROSS)


class FakeSpot:
    def __init__(self, wallets: Wallets) -> None:
        self.wallets = wallets

    async def ensure_started(self) -> None:
        return None

    def write(self, kind: str, mutate: Callable[[], None]) -> None:
        mutate()

    def reload(self) -> None:
        return None


class Harness:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.db = Database(path)
        self.now = T0
        self.prices: dict[str, Decimal] = {"BTC": D("50000")}
        self.spot = FakeSpot(Wallets({"BTC": D("2")}))
        self.events: list[FeedDraft] = []
        self.service = self._service()

    def _service(self) -> MarginService:
        return MarginService(
            SqliteMarginJournal(self.db),
            self.spot,
            self.db.transaction,
            default_margin_rules,
            lambda asset: self.prices.get(asset),
            lambda: self.now,
            self.events.extend,
        )

    def restart(self) -> MarginService:
        self.db = Database(self.path)
        self.service = self._service()
        return self.service

    def free(self, asset: str) -> Decimal:
        return self.spot.wallets.spot.balance(asset).free


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path / "ticker.db")


async def _open_loan(h: Harness) -> None:
    await h.service.transfer(CROSS, "BTC", D("2"), True)
    await h.service.borrow(CROSS, "USDT", D("60000"))


async def test_tick_charges_hourly_interest_once_per_hour(harness: Harness) -> None:
    await _open_loan(harness)
    harness.now = T0 + int(2.5 * HOUR_MS)
    await harness.service.tick()
    await harness.service.tick()  # same time: nothing new
    view = await harness.service.view(CROSS)
    assert view["interest_charged"] == "18"
    assert len(SqliteMarginJournal(harness.db).load("cross")) == 4  # open, transfer, borrow, tick


async def test_restart_does_not_charge_interest_twice(harness: Harness) -> None:
    await _open_loan(harness)
    harness.now = T0 + int(2.5 * HOUR_MS)
    await harness.service.tick()
    restarted = harness.restart()
    await restarted.start()
    await restarted.tick()  # the same instant after the restart: still 18
    assert (await restarted.view(CROSS))["interest_charged"] == "18"
    harness.now = T0 + int(3.5 * HOUR_MS)
    await restarted.tick()  # slot 4 is new: 60,000 x 0.0001 = 6 more, total 24
    assert (await restarted.view(CROSS))["interest_charged"] == "24"
    again = harness.restart()
    await again.start()
    await again.tick()
    assert (await again.view(CROSS))["interest_charged"] == "24"


async def test_tick_liquidates_and_emits_one_event(harness: Harness) -> None:
    await _open_loan(harness)
    harness.now = T0 + int(3.5 * HOUR_MS)
    harness.prices["BTC"] = D("3000")
    # Debt 60,024 (4 hours). Collateral 6,000 + 60,000 = 66,000; level 1.0996 <= 1.1.
    # Fee 2% of 60,024 = 1,200.48; the spot wallet gets 66,000 - 60,024 - 1,200.48 = 4,775.52 USDT.
    await harness.service.tick()
    assert harness.free("USDT") == D("4775.52")
    assert (await harness.service.view(CROSS))["liquidations"] == 1
    assert [e.kind for e in harness.events] == ["risk_stop"]
    await harness.service.tick()
    assert len(harness.events) == 1
