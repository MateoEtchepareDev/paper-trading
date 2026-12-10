"""F28 phase A (service and A3): the margin service on a real SQLite journal, with a spot wallet.
Hand numbers are in the comments. A3: the service path and a pure run of the same commands
(domain apply_command) end in the same account on the same scripted path."""

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.margin import MarginService, MarginSpec
from papertrading.domain.errors import DomainError, fmt_decimal
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin import (
    HOUR_MS,
    KIND_BORROW,
    KIND_IN,
    KIND_OUT,
    KIND_REPAY,
    MarginAccount,
    MarginCommand,
    apply_command,
    terms_for,
)
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.exchange.wallet import Wallets

D = Decimal
T0 = 1_700_000_000_000
H = HOUR_MS
CROSS = MarginSpec(MarginMode.CROSS)
Step = tuple[str, str, Decimal, int, Decimal]  # kind, asset, amount, ms offset, BTC price


class Clock:
    def __init__(self) -> None:
        self.now = T0


class FakeSpot:
    """The spot side of PaperBook without its persistence: write applies the change."""

    def __init__(self, wallets: Wallets) -> None:
        self.wallets = wallets
        self.writes: list[str] = []

    async def ensure_started(self) -> None:
        return None

    def write(self, kind: str, mutate: Callable[[], None]) -> None:
        mutate()
        self.writes.append(kind)

    def reload(self) -> None:
        return None


class Harness:
    def __init__(self, path: Path, balances: dict[str, Decimal]) -> None:
        self.path = path
        self.db = Database(path)
        self.clock = Clock()
        self.prices: dict[str, Decimal] = {"BTC": D("50000")}
        self.spot = FakeSpot(Wallets(balances))
        self.service = self._service()

    def _service(self) -> MarginService:
        return MarginService(
            SqliteMarginJournal(self.db),
            self.spot,
            self.db.transaction,
            default_margin_rules,
            lambda asset: self.prices.get(asset),
            lambda: self.clock.now,
        )

    def restart(self) -> MarginService:
        self.db = Database(self.path)
        self.service = self._service()
        return self.service

    def rows(self, owner: str = "cross") -> int:
        return len(SqliteMarginJournal(self.db).load(owner))

    def free(self, asset: str) -> Decimal:
        return self.spot.wallets.spot.balance(asset).free


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path / "margin.db", {"USDT": D("5000"), "BTC": D("2")})


async def test_transfer_in_moves_spot_into_the_margin_account(harness: Harness) -> None:
    view = await harness.service.transfer(CROSS, "USDT", D("1000"), True)
    assert harness.free("USDT") == D("4000")
    assert view["collateral"] == {"USDT": "1000"}
    assert harness.spot.writes == ["margin_transfer"]


async def test_transfer_out_returns_collateral_to_spot(harness: Harness) -> None:
    await harness.service.transfer(CROSS, "USDT", D("1000"), True)
    view = await harness.service.transfer(CROSS, "USDT", D("400"), False)
    assert harness.free("USDT") == D("4400")
    assert view["collateral"] == {"USDT": "600"}


async def test_insufficient_spot_refuses_and_writes_nothing(harness: Harness) -> None:
    with pytest.raises(DomainError) as err:
        await harness.service.transfer(CROSS, "USDT", D("6000"), True)
    assert err.value.info.code == "insufficient_balance"
    assert harness.free("USDT") == D("5000")
    assert harness.rows() == 0


async def test_borrow_repay_and_restart_give_the_same_account(harness: Harness) -> None:
    # Deposit 1,000; borrow 1,000 at T0 (level 2.0); at 1.5 h repay 1,000.20 (interest 0.20).
    await harness.service.transfer(CROSS, "USDT", D("1000"), True)
    await harness.service.borrow(CROSS, "USDT", D("1000"))
    harness.clock.now = T0 + 3 * H // 2
    before = await harness.service.repay(CROSS, "USDT", D("1000.20"))
    assert before["loans"] == {}
    assert before["collateral"] == {"USDT": "999.8"}
    assert before["interest_charged"] == "0.2"
    restarted = harness.restart()
    await restarted.start()
    assert await restarted.view(CROSS) == before


async def test_refused_borrow_writes_no_row(harness: Harness) -> None:
    # 1 BTC at 50,000 in the margin account; borrow 40,000 (level 90,000 / 40,000 = 2.25).
    # At BTC 20,000: collateral 20,000 + 40,000 credited = 60,000 over 40,000 = 1.5, so the
    # next borrow of 30,000 gives 90,000 / 70,000 = 1.2857, at or under 1.3: refused.
    await harness.service.transfer(CROSS, "BTC", D("1"), True)
    await harness.service.borrow(CROSS, "USDT", D("40000"))
    harness.prices["BTC"] = D("20000")
    rows = harness.rows()
    with pytest.raises(DomainError) as err:
        await harness.service.borrow(CROSS, "USDT", D("30000"))
    assert err.value.info.code == "margin_level_too_low"
    assert harness.rows() == rows


async def test_leverage_is_fixed_when_the_account_opens(harness: Harness) -> None:
    await harness.service.transfer(CROSS, "USDT", D("100"), True)
    with pytest.raises(DomainError) as err:
        await harness.service.transfer(MarginSpec(MarginMode.CROSS, 5), "USDT", D("1"), True)
    assert err.value.info.code == "margin_leverage_invalid"


async def test_isolated_pair_holds_only_its_assets(harness: Harness) -> None:
    iso = MarginSpec(MarginMode.ISOLATED, None, "BTCUSDT")
    with pytest.raises(DomainError) as err:
        await harness.service.transfer(iso, "ETH", D("1"), True)
    assert err.value.info.code == "margin_asset_not_allowed"


async def test_liquidation_returns_usdt_to_spot(harness: Harness) -> None:
    # 2 BTC into the margin account; borrow 60,000 at 50,000 (level 160,000 / 60,000 = 2.67).
    # All at T0, so no interest. At BTC 3,000: collateral 6,000 + 60,000 = 66,000 over 60,000
    # = 1.1, at the liquidation ratio. Fee 2% x 60,000 = 1,200. Returned 66,000 - 60,000 - 1,200
    # = 4,800 USDT to the spot wallet.
    await harness.service.transfer(CROSS, "BTC", D("2"), True)
    await harness.service.borrow(CROSS, "USDT", D("60000"))
    harness.prices["BTC"] = D("3000")
    view = await harness.service.transfer(CROSS, "BTC", D("0.1"), False)
    assert view["liquidations"] == 1
    assert view["collateral"] == {}
    assert harness.free("USDT") == D("5000") + D("4800")
    assert harness.free("BTC") == D("0")
    assert harness.spot.writes[-1] == "margin_liquidation"


PLAIN: list[Step] = [
    (KIND_IN, "USDT", D("1000"), 0, D("50000")),
    (KIND_BORROW, "USDT", D("1000"), H // 2, D("50000")),
    (KIND_REPAY, "USDT", D("500"), 5 * H // 2, D("50000")),
    (KIND_OUT, "USDT", D("100"), 5 * H, D("50000")),
]
# Interest on the 1,000 loan opened at 0.5 h: at 2.5 h, 2 slots x 0.10 = 0.20. The repay of 500
# clears 0.20 interest and 499.80 principal, so 500.20 principal is left. At 5 h, 3 more slots at
# 500.20 x 0.0001 = 0.15006. Total interest charged 0.35006; collateral 2,000 - 500 - 100 = 1,400.
LIQUIDATE: list[Step] = [
    (KIND_IN, "BTC", D("2"), 0, D("50000")),
    (KIND_BORROW, "USDT", D("60000"), 0, D("50000")),
    # At 1 h the loan has 1 slot: 60,000 x 0.0001 = 6. Collateral 6,000 + 60,000 = 66,000 over
    # 60,006 = 1.0999, at or under 1.1: liquidated. Fee 2% x 60,006 = 1,200.12. Returned
    # 66,000 - 60,006 - 1,200.12 = 4,793.88 USDT.
    (KIND_OUT, "BTC", D("0.1"), H, D("3000")),
]


async def _run_service(harness: Harness, steps: list[Step]) -> dict[str, Any]:
    view: dict[str, Any] = {}
    for kind, asset, amount, offset, btc in steps:
        harness.clock.now = T0 + offset
        harness.prices["BTC"] = btc
        if kind == KIND_BORROW:
            view = await harness.service.borrow(CROSS, asset, amount)
        elif kind == KIND_REPAY:
            view = await harness.service.repay(CROSS, asset, amount)
        else:
            view = await harness.service.transfer(CROSS, asset, amount, kind == KIND_IN)
    return view


def _run_pure(steps: list[Step]) -> MarginAccount:
    rules = default_margin_rules()
    acc = MarginAccount(terms_for(MarginMode.CROSS, rules.tier(MarginMode.CROSS, 3), rules, None))
    for kind, asset, amount, offset, btc in steps:
        acc = apply_command(
            acc, MarginCommand(kind, T0 + offset, asset, amount, {"BTC": btc})
        ).account
    return acc


@pytest.mark.parametrize(
    ("steps", "balances", "usdt_after"),
    [
        (PLAIN, {"USDT": D("5000")}, D("4000")),
        (LIQUIDATE, {"USDT": D("5000"), "BTC": D("2")}, D("9793.88")),
    ],
    ids=["plain", "liquidated"],
)
async def test_a3_service_matches_the_pure_path(
    tmp_path: Path, steps: list[Step], balances: dict[str, Decimal], usdt_after: Decimal
) -> None:
    harness = Harness(tmp_path / "a3.db", balances)
    view = await _run_service(harness, steps)
    pure = _run_pure(steps)
    assert view["collateral"] == {a: fmt_decimal(q) for a, q in pure.collateral.items()}
    assert view["interest_charged"] == fmt_decimal(pure.interest_charged)
    assert view["liquidations"] == pure.liquidations
    assert view["min_level"] == (None if pure.min_level is None else fmt_decimal(pure.min_level))
    assert harness.rows() == len(steps) + 1  # the open row and one per command
    if steps is LIQUIDATE:
        assert harness.free("USDT") == usdt_after
    else:
        assert view["interest_charged"] == "0.35006"
        assert view["collateral"] == {"USDT": "1400"}


async def test_a3_a_restart_rebuilds_the_liquidated_path(tmp_path: Path) -> None:
    harness = Harness(tmp_path / "restart.db", {"USDT": D("5000"), "BTC": D("2")})
    before = await _run_service(harness, LIQUIDATE)
    restarted = harness.restart()
    await restarted.start()
    assert await restarted.view(CROSS) == before
    assert before["liquidations"] == 1
