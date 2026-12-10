"""F28 phase A fixes: the bad debt of a liquidation in the view and the feed line, the most each
asset can borrow, and the isolated bound. Every expected number is worked by hand in the comments.

Fixed terms: hourly rate 0.01%, liquidation fee 2%. Cross 3x: margin call 1.3, liquidation 1.1.
Isolated 3x (BTCUSDT): margin call 1.2, liquidation 1.18. BTC at 50,000 unless stated.
"""

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.margin import MarginService, MarginSpec
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.exchange.wallet import Wallets

D = Decimal
T0 = 1_700_000_000_000
CROSS = MarginSpec(MarginMode.CROSS)
ISOLATED = MarginSpec(MarginMode.ISOLATED, symbol="BTCUSDT")


class FakeSpot:
    def __init__(self, wallets: Wallets) -> None:
        self.wallets = wallets

    async def ensure_started(self) -> None:
        return None

    def write(self, kind: str, mutate: Callable[[], None]) -> None:
        mutate()

    def reload(self) -> None:
        return None


class Rig:
    def __init__(self, path: Path) -> None:
        self.db = Database(path)
        self.now = T0
        self.prices: dict[str, Decimal] = {"BTC": D("50000")}
        self.events: list[Any] = []
        self.spot = FakeSpot(Wallets({"USDT": D("5000"), "BTC": D("2")}))
        self.service = MarginService(
            SqliteMarginJournal(self.db),
            self.spot,
            self.db.transaction,
            default_margin_rules,
            lambda asset: self.prices.get(asset),
            lambda: self.now,
            self.events.extend,
        )


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    return Rig(tmp_path / "f28a_fixes.db")


async def test_max_borrowable_cross_with_btc_collateral_and_usdt_debt(rig: Rig) -> None:
    # 2 BTC = 100,000 in; borrow 60,000 USDT (credited to the account): collateral 160,000, debt
    # 60,000. Bound in USDT = (160,000 - 1.3 x 60,000) / (1.3 - 1) = 82,000 / 0.3 = 273,333.33...
    # USDT: 273,333.33333333 (rounded down to 8 places). BTC: that / 50,000 = 5.46666666...
    await rig.service.transfer(CROSS, "BTC", D("2"), True)
    await rig.service.borrow(CROSS, "USDT", D("60000"))
    view = await rig.service.view(CROSS)
    assert view["max_borrowable"] == {"BTC": "5.46666666", "USDT": "273333.33333333"}


async def test_max_borrowable_isolated_pair_is_the_pair_only(rig: Rig) -> None:
    # 1,000 USDT in, no debt: bound in USDT = 1,000 / (1.2 - 1) = 5,000. BTC: 5,000 / 50,000 = 0.1.
    await rig.service.transfer(ISOLATED, "USDT", D("1000"), True)
    view = await rig.service.view(ISOLATED)
    assert view["max_borrowable"] == {"BTC": "0.1", "USDT": "5000"}


async def test_bad_debt_is_in_the_view_and_the_feed_line(rig: Rig) -> None:
    # 2 BTC at 500 = 1,000 against 60,000 owed and a 1,200 fee: shortfall 60,200.
    await rig.service.transfer(CROSS, "BTC", D("2"), True)
    await rig.service.borrow(CROSS, "USDT", D("60000"))
    await rig.service.transfer(CROSS, "USDT", D("60000"), False)
    rig.prices["BTC"] = D("500")
    await rig.service.tick()
    view = await rig.service.view(CROSS)
    assert view["bad_debt"] == "60200"
    assert view["liquidations"] == 1
    assert any("Bad debt: 60200 USDT." in str(e) for e in rig.events)


async def test_liquidation_without_shortfall_shows_no_bad_debt(rig: Rig) -> None:
    # 2 BTC at 33,000 = 66,000 against 60,000 owed: fee 1,200, returned 4,800, shortfall 0.
    await rig.service.transfer(CROSS, "BTC", D("2"), True)
    await rig.service.borrow(CROSS, "USDT", D("60000"))
    await rig.service.transfer(CROSS, "USDT", D("60000"), False)
    rig.prices["BTC"] = D("33000")
    await rig.service.tick()
    view = await rig.service.view(CROSS)
    assert view["bad_debt"] == "0"
    assert view["liquidations"] == 1
    assert len(rig.events) == 1
    assert "Bad debt" not in str(rig.events[0])
