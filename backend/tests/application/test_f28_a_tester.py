"""F28 phase A, tester pass: interest, margin level, borrow limits, money reconciliation and MCP
through the real protocol. Every expected number is worked by hand in the comments.

Fixed terms (domain/exchange/margin_rules.py defaults): hourly rate 0.01% (0.0001), liquidation fee
2%. Cross 3x: margin call 1.3, liquidation 1.1. Isolated 3x (BTCUSDT): margin call 1.2,
liquidation 1.18. A started hour is charged in full, and the level counts the interest.
"""

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from application.paper_support import BTCUSDT
from papertrading.adapters.inbound.mcp.margin_tools import MarginTools
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.margin_journal import SqliteMarginJournal
from papertrading.application.margin import MarginService, MarginSpec
from papertrading.domain.engine.settings import BacktestSettings
from papertrading.domain.engine.step import Engine
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin import (
    HOUR_MS,
    KIND_TICK,
    Liquidation,
    Loan,
    MarginAccount,
    MarginCommand,
    MarginStatus,
    MarginTerms,
    apply_command,
    terms_for,
)
from papertrading.domain.exchange.margin_rules import default_margin_rules
from papertrading.domain.exchange.wallet import Wallets
from papertrading.domain.models import Candle

D = Decimal
T0 = 1_700_000_000_000
H = HOUR_MS
CROSS = MarginSpec(MarginMode.CROSS)
MIN = 60_000


def cross_terms() -> MarginTerms:
    rules = default_margin_rules()
    return terms_for(MarginMode.CROSS, rules.tier(MarginMode.CROSS, 3), rules, None)


def iso_terms() -> MarginTerms:
    rules = default_margin_rules()
    return terms_for(MarginMode.ISOLATED, rules.tier(MarginMode.ISOLATED, 3), rules, "BTCUSDT")


def loan_usdt(principal: str, opened: int = T0) -> dict[str, Loan]:
    return {"USDT": Loan(D(principal), D(0), opened, 0)}


# ---------------------------------------------------------------- 1. interest (domain)


def test_interest_exactly_at_one_hour_is_one_hour_charged() -> None:
    # 1,000 x 0.0001 x 1 slot = 0.10. Exactly one hour elapsed is one slot, not two.
    acc = MarginAccount(cross_terms(), loans=loan_usdt("1000"))
    assert acc.accrue(T0 + H).loans["USDT"].interest == D("0.10")


def test_one_hour_and_one_millisecond_is_two_hours_charged() -> None:
    # Past the boundary by 1 ms starts the second hour: 2 x 0.10 = 0.20.
    acc = MarginAccount(cross_terms(), loans=loan_usdt("1000"))
    assert acc.accrue(T0 + H + 1).loans["USDT"].interest == D("0.20")


def test_partial_hours_are_charged_as_full_hours() -> None:
    # 0.4 h -> 1 hour = 0.10. 2.5 h -> 3 hours = 0.30. Exactly 3 h -> 3 hours = 0.30 (not 0.40).
    acc = MarginAccount(cross_terms(), loans=loan_usdt("1000"))
    assert acc.accrue(T0 + 2 * H // 5).loans["USDT"].interest == D("0.10")
    assert acc.accrue(T0 + 5 * H // 2).loans["USDT"].interest == D("0.30")
    assert acc.accrue(T0 + 3 * H).loans["USDT"].interest == D("0.30")


def test_repay_mid_hour_clears_the_started_hour() -> None:
    # Borrowed 1,000 at T0 with 2,000 in the account. At 0.5 h the started hour is 0.10 interest.
    # Repay 1,000.10 clears it: 2,000 - 1,000.10 = 999.90 left, no loan.
    acc = MarginAccount(cross_terms(), {"USDT": D("2000")}, loan_usdt("1000"))
    done = acc.repay("USDT", D("1000.10"), T0 + H // 2, {})
    assert done.loans == {}
    assert done.collateral == {"USDT": D("999.90")}
    assert done.interest_charged == D("0.10")


def test_repay_mid_hour_of_principal_leaves_the_rest_as_principal() -> None:
    # Repay 1,000.00 at 0.5 h: interest 0.10 first, then 999.90 principal. Left: 0.10 principal,
    # 0 interest. Collateral 2,000 - 1,000 = 1,000.
    acc = MarginAccount(cross_terms(), {"USDT": D("2000")}, loan_usdt("1000"))
    done = acc.repay("USDT", D("1000"), T0 + H // 2, {})
    assert done.loans["USDT"].principal == D("0.10")
    assert done.loans["USDT"].interest == D("0")
    assert done.collateral == {"USDT": D("1000")}


def test_repay_above_principal_plus_started_hour_is_refused() -> None:
    # Owed at 0.5 h is 1,000 + 0.10 = 1,000.10; 1,000.11 is more than owed.
    acc = MarginAccount(cross_terms(), {"USDT": D("2000")}, loan_usdt("1000"))
    with pytest.raises(DomainError) as err:
        acc.repay("USDT", D("1000.11"), T0 + H // 2, {})
    assert err.value.info.code == "margin_repay_too_large"


class Clock:
    def __init__(self) -> None:
        self.now = T0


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

    def rows(self) -> int:
        return len(SqliteMarginJournal(self.db).load("cross"))

    def free(self, asset: str) -> Decimal:
        return self.spot.wallets.spot.balance(asset).free


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path / "f28a.db", {"USDT": D("5000"), "BTC": D("2")})


async def test_interest_over_three_hours_across_restarts_is_not_charged_twice(
    harness: Harness,
) -> None:
    # Deposit 1,000 and borrow 1,000 at T0. Ticks at 1 h, 2 h and 3 h, with a restart between each.
    # Each started hour is 1,000 x 0.0001 = 0.10, so the total is 0.30 and not more.
    await harness.service.transfer(CROSS, "USDT", D("1000"), True)
    await harness.service.borrow(CROSS, "USDT", D("1000"))
    for hours in (1, 2, 3):
        harness.clock.now = T0 + hours * H
        restarted = harness.restart()
        await restarted.start()
        await restarted.tick()
        view = await restarted.view(CROSS)
        assert D(view["interest_charged"]) == D("0.10") * hours
    # A second tick at the same time charges nothing more.
    await harness.service.tick()
    view = await harness.service.view(CROSS)
    assert D(view["interest_charged"]) == D("0.30")
    assert D(view["loans"]["USDT"]["interest"]) == D("0.30")


async def test_restart_at_three_hours_rebuilds_the_same_debt(harness: Harness) -> None:
    # Same as above with one restart: the debt rebuilt from the journal is 1,000.30 USDT at 3 h.
    await harness.service.transfer(CROSS, "USDT", D("1000"), True)
    await harness.service.borrow(CROSS, "USDT", D("1000"))
    harness.clock.now = T0 + 3 * H
    await harness.service.tick()
    before = await harness.service.view(CROSS)
    restarted = harness.restart()
    await restarted.start()
    assert await restarted.view(CROSS) == before
    assert D(before["loans"]["USDT"]["principal"]) + D(before["loans"]["USDT"]["interest"]) == (
        D("1000.30")
    )


# ---------------------------------------------------------------- 2. margin level and status


def test_cross_margin_call_boundary_is_inclusive() -> None:
    # 2 BTC; loan 60,000 USDT. Level = 2 p / 60,000. At p = 39,000 the level is exactly 1.3,
    # which is at the margin call, so it is a margin call. At 39,000.01 it is above, so OK.
    acc = MarginAccount(cross_terms(), {"BTC": D("2")}, loan_usdt("60000"))
    assert acc.status({"BTC": D("39000")}) is MarginStatus.MARGIN_CALL
    assert acc.status({"BTC": D("39000.01")}) is MarginStatus.OK


def test_cross_liquidation_boundary_is_inclusive() -> None:
    # Level exactly 1.1 at p = 33,000 (2 x 33,000 / 60,000): at the liquidation level, so
    # liquidation. At 33,000.01 the level is above 1.1 and below 1.3: a margin call only.
    acc = MarginAccount(cross_terms(), {"BTC": D("2")}, loan_usdt("60000"))
    assert acc.status({"BTC": D("33000")}) is MarginStatus.LIQUIDATION
    assert acc.status({"BTC": D("33000.01")}) is MarginStatus.MARGIN_CALL


def test_cross_trigger_prices_are_exact() -> None:
    # 2 BTC, loan 60,000: price for level 1.3 is 1.3 x 60,000 / 2 = 39,000; for 1.1, 33,000.
    acc = MarginAccount(cross_terms(), {"BTC": D("2")}, loan_usdt("60000"))
    prices = {"BTC": D("50000")}
    assert acc.trigger_price("BTC", D("1.3"), prices) == D("39000")
    assert acc.trigger_price("BTC", D("1.1"), prices) == D("33000")


def test_isolated_boundaries_are_inclusive() -> None:
    # Isolated BTCUSDT: 0.5 BTC held, 2,000 USDT owed. Level = 0.5 p / 2,000.
    # Margin call 1.2 at p = 4,800 exactly (call); 4,800.01 is above (OK).
    # Liquidation 1.18 at p = 4,720 exactly (liquidation); 4,720.01 is a margin call only.
    acc = MarginAccount(iso_terms(), {"BTC": D("0.5")}, loan_usdt("2000"))
    assert acc.status({"BTC": D("4800")}) is MarginStatus.MARGIN_CALL
    assert acc.status({"BTC": D("4800.01")}) is MarginStatus.OK
    assert acc.status({"BTC": D("4720")}) is MarginStatus.LIQUIDATION
    assert acc.status({"BTC": D("4720.01")}) is MarginStatus.MARGIN_CALL


def test_level_counts_the_interest() -> None:
    # 2,000 in the account, 1,000 owed with 0.10 interest at 1 h: level 2,000 / 1,000.10.
    acc = MarginAccount(
        cross_terms(),
        {"USDT": D("2000")},
        {"USDT": Loan(D("1000"), D("0.10"), T0, 1)},
    )
    assert acc.level({}) == D("2000") / D("1000.10")


def test_liquidation_at_the_trigger_repays_the_debt_and_takes_2_percent() -> None:
    # 2 BTC at 33,000 = 66,000. Debt 60,000, no interest at T0. Fee 2% x 60,000 = 1,200.
    # Returned 66,000 - 60,000 - 1,200 = 4,800. Loans and collateral are cleared.
    acc = MarginAccount(cross_terms(), {"BTC": D("2")}, loan_usdt("60000"))
    outcome = apply_command(acc, MarginCommand(KIND_TICK, T0, prices={"BTC": D("33000")}))
    assert outcome.liquidation == Liquidation(
        proceeds=D("66000"), debt=D("60000"), fee=D("1200"), returned=D("4800"), shortfall=D("0")
    )
    assert outcome.account.loans == {}
    assert outcome.account.collateral == {}
    assert outcome.account.liquidations == 1


def test_bad_debt_is_reported_as_a_shortfall_in_the_domain() -> None:
    # 2 BTC at 500 = 1,000 against 60,000 owed. Fee 1,200. Nothing returned.
    # Shortfall 1,000 + 0 - 60,000 - 1,200 = -60,200: bad debt of 60,200 USDT.
    acc = MarginAccount(cross_terms(), {"BTC": D("2")}, loan_usdt("60000"))
    outcome = apply_command(acc, MarginCommand(KIND_TICK, T0, prices={"BTC": D("500")}))
    assert outcome.liquidation is not None
    assert outcome.liquidation.returned == D("0")
    assert outcome.liquidation.shortfall == D("60200")


async def test_bad_debt_is_shown_to_the_person_after_a_liquidation(harness: Harness) -> None:
    # Same 60,200 bad debt as the domain test, through the service. The view and the feed should
    # show it; today the view only shows liquidations=1 and the feed line has no amount.
    events: list[Any] = []
    service = MarginService(
        SqliteMarginJournal(harness.db),
        harness.spot,
        harness.db.transaction,
        default_margin_rules,
        lambda asset: harness.prices.get(asset),
        lambda: harness.clock.now,
        events.extend,
    )
    await service.transfer(CROSS, "BTC", D("2"), True)
    await service.borrow(CROSS, "USDT", D("60000"))
    await service.transfer(CROSS, "USDT", D("60000"), False)
    harness.prices["BTC"] = D("500")
    await service.tick()
    view = await service.view(CROSS)
    assert view["liquidations"] == 1
    assert view["loans"] == {}
    shown = str(view) + str([str(e) for e in events])
    assert "60200" in shown


async def test_refused_transfer_out_at_exactly_the_margin_call(harness: Harness) -> None:
    # 2 BTC in; borrow 60,000 (the borrowed USDT is credited to the account, level 2.67); move the
    # 60,000 USDT out to spot (level 2 x 50,000 / 60,000 = 1.67). Then taking out 0.44 BTC leaves
    # 1.56 BTC: level 1.56 x 50,000 / 60,000 = 78,000 / 60,000 = 1.3 exactly, at the call: refused.
    # Taking out 0.43 leaves 78,500 / 60,000 = 1.3083: allowed.
    await harness.service.transfer(CROSS, "BTC", D("2"), True)
    await harness.service.borrow(CROSS, "USDT", D("60000"))
    await harness.service.transfer(CROSS, "USDT", D("60000"), False)
    rows = harness.rows()
    with pytest.raises(DomainError) as err:
        await harness.service.transfer(CROSS, "BTC", D("0.44"), False)
    assert err.value.info.code == "margin_level_too_low"
    assert harness.rows() == rows
    view = await harness.service.transfer(CROSS, "BTC", D("0.43"), False)
    assert view["collateral"] == {"BTC": "1.57"}


# ---------------------------------------------------------------- 3. borrow limits and refusals


async def test_max_borrow_with_300_deposited_is_just_under_1000(harness: Harness) -> None:
    # Deposit 300 USDT. Borrow X: level (300 + X) / X > 1.3 only while X < 1,000 (0.3 X < 300).
    # X = 1,000 gives exactly 1.3: refused. X = 999.99 gives 1,299.99 / 999.99 = 1.300013: allowed.
    await harness.service.transfer(CROSS, "USDT", D("300"), True)
    rows = harness.rows()
    with pytest.raises(DomainError) as err:
        await harness.service.borrow(CROSS, "USDT", D("1000"))
    assert err.value.info.code == "margin_level_too_low"
    assert harness.rows() == rows
    view = await harness.service.borrow(CROSS, "USDT", D("999.99"))
    assert D(view["loans"]["USDT"]["principal"]) == D("999.99")
    assert D(view["level"]) > D("1.3")


async def test_repay_more_than_owed_is_refused_and_exact_repay_clears(harness: Harness) -> None:
    # Deposit 1,000, borrow 1,000 at T0. At 1 h owed is 1,000 + 0.10 = 1,000.10.
    await harness.service.transfer(CROSS, "USDT", D("1000"), True)
    await harness.service.borrow(CROSS, "USDT", D("1000"))
    harness.clock.now = T0 + H
    with pytest.raises(DomainError) as err:
        await harness.service.repay(CROSS, "USDT", D("1000.11"))
    assert err.value.info.code == "margin_repay_too_large"
    view = await harness.service.repay(CROSS, "USDT", D("1000.10"))
    assert view["loans"] == {}
    assert view["collateral"] == {"USDT": "999.9"}


async def test_repay_in_another_asset_is_refused(harness: Harness) -> None:
    # Only USDT is owed. Repaying BTC is refused as not borrowed, and nothing is written.
    await harness.service.transfer(CROSS, "USDT", D("1000"), True)
    await harness.service.borrow(CROSS, "USDT", D("1000"))
    rows = harness.rows()
    with pytest.raises(DomainError) as err:
        await harness.service.repay(CROSS, "BTC", D("0.01"))
    assert err.value.info.code == "margin_not_borrowed"
    assert harness.rows() == rows


@pytest.mark.parametrize(
    "bad",
    [
        D("NaN"),
        D("Infinity"),
        D("-Infinity"),
        D("0"),
        D("-1"),
    ],
)
async def test_service_refuses_nan_and_infinity_amounts(harness: Harness, bad: Decimal) -> None:
    # The service is called by the MCP and REST adapters, which already refuse these. The
    # application layer should refuse them too, as a DomainError, and write nothing.
    rows = harness.rows()
    with pytest.raises(DomainError):
        await harness.service.transfer(CROSS, "USDT", bad, True)
    with pytest.raises(DomainError):
        await harness.service.borrow(CROSS, "USDT", bad)
    assert harness.rows() == rows


# ---------------------------------------------------------------- 4. money reconciliation


async def test_money_reconciles_to_the_cent_after_borrow_interest_repay_and_transfer_back(
    harness: Harness,
) -> None:
    # Start: spot 5,000 USDT and 2 BTC. Move 1,000 USDT in (spot 4,000). Borrow 1,000 at T0
    # (margin 2,000 USDT, owed 1,000). At 1 h interest 0.10. Repay 1,000.10 (margin 999.90, owed
    # 0). Move 999.90 back (spot 4,999.90). Spot USDT 4,999.90 + 0.10 interest paid = 5,000.
    # BTC stays 2 in spot. The margin account ends empty.
    await harness.service.transfer(CROSS, "USDT", D("1000"), True)
    await harness.service.borrow(CROSS, "USDT", D("1000"))
    harness.clock.now = T0 + H
    await harness.service.tick()
    await harness.service.repay(CROSS, "USDT", D("1000.10"))
    view = await harness.service.transfer(CROSS, "USDT", D("999.90"), False)
    assert view["collateral"] == {}
    assert view["loans"] == {}
    assert view["interest_charged"] == "0.1"
    assert harness.free("USDT") == D("4999.90")
    assert harness.free("BTC") == D("2")
    paid = D(view["interest_charged"])
    assert harness.free("USDT") + paid == D("5000")
    assert harness.spot.wallets.spot.balance("BTC").total == D("2")


def test_backtest_reconciles_a_trade_and_interest_to_the_cent() -> None:
    # Backtest: 1,000 USDT, buy 0.06 BTC at 50,000 (3,000) with no fees. The buffer locks 3,150,
    # so 2,150 is borrowed. Wallet after the fill: 0.06 BTC and 150 USDT. At 60 minutes the one
    # started hour is 2,150 x 0.0001 = 0.215. Equity = 0.06 x 50,000 + 150 - (2,150 + 0.215)
    # = 3,150 - 2,150.215 = 999.785, which is the 1,000 less the 0.215 interest.
    symbols = {"BTCUSDT": BTCUSDT}
    settings = BacktestSettings(
        symbol="BTCUSDT",
        initial_balances={"USDT": D("1000"), "BTC": D("0")},
        fees=FeeSchedule(maker=D("0"), taker=D("0")),
        slippage_bps=D("0"),
        margin=terms_for(
            MarginMode.ISOLATED,
            default_margin_rules().tier(MarginMode.ISOLATED, 3),
            default_margin_rules(),
            "BTCUSDT",
        ),
    )
    eng = Engine(settings, symbols)
    candles = [
        Candle(t=k * MIN, o=50000.0, h=50000.0, l=50000.0, c=50000.0, v=1.0) for k in range(61)
    ]
    for i, candle in enumerate(candles):
        eng.process(candle)
        orders = [{"side": "BUY", "type": "MARKET", "quantity": "0.06"}] if i == 0 else []
        eng.submit(orders, candle)
    assert eng.margin is not None
    assert eng.wallet.balance("BTC").total == D("0.06")
    assert eng.wallet.balance("USDT").total == D("150")
    assert eng.margin.account.interest_charged == D("0.215")
    assert eng.equity_curve[-1].equity == D("999.785")


# ---------------------------------------------------------------- 5. MCP through the protocol


def mcp_server(tmp_path: Path, spot: FakeSpot) -> FastMCP:
    db = Database(tmp_path / "f28a_mcp.sqlite")
    service = MarginService(
        SqliteMarginJournal(db),
        spot,
        db.transaction,
        default_margin_rules,
        lambda asset: D("1") if asset == "USDT" else None,
        lambda: T0,
    )
    server = FastMCP("f28a-tester")
    MarginTools(service).register(server)
    return server


async def test_mcp_borrow_then_repay_over_the_protocol(tmp_path: Path) -> None:
    # 1,000 USDT in (spot 4,000). Borrow 1,000: margin 2,000, owed 1,000, level 2.
    # Repay 1,000: owed 0, margin 1,000 (the spot wallet is 4,000 until a transfer back).
    spot = FakeSpot(Wallets({"USDT": D("5000")}))
    server = mcp_server(tmp_path, spot)
    async with create_connected_server_and_client_session(server) as client:
        moved = await client.call_tool(
            "transfer_margin", {"asset": "usdt", "amount": "1000", "direction": "to_margin"}
        )
        assert not moved.isError
        borrowed = await client.call_tool("borrow", {"asset": "USDT", "amount": "1000"})
        assert not borrowed.isError
        assert borrowed.structuredContent is not None
        assert borrowed.structuredContent["collateral"] == {"USDT": "2000"}
        assert borrowed.structuredContent["loans"] == {
            "USDT": {"principal": "1000", "interest": "0"}
        }
        assert D(borrowed.structuredContent["level"]) == D("2")
        repaid = await client.call_tool("repay", {"asset": "USDT", "amount": "1000"})
        assert not repaid.isError
        assert repaid.structuredContent is not None
        assert repaid.structuredContent["loans"] == {}
        assert repaid.structuredContent["collateral"] == {"USDT": "1000"}
        assert spot.wallets.spot.balance("USDT").free == D("4000")
        again = await client.call_tool("repay", {"asset": "USDT", "amount": "1"})
        assert again.isError


async def test_mcp_refuses_nan_infinity_and_a_repay_above_owed(tmp_path: Path) -> None:
    spot = FakeSpot(Wallets({"USDT": D("5000")}))
    server = mcp_server(tmp_path, spot)
    async with create_connected_server_and_client_session(server) as client:
        await client.call_tool(
            "transfer_margin", {"asset": "USDT", "amount": "1000", "direction": "to_margin"}
        )
        await client.call_tool("borrow", {"asset": "USDT", "amount": "1000"})
        for amount in ("NaN", "Infinity", "-1", "0"):
            result = await client.call_tool("borrow", {"asset": "USDT", "amount": amount})
            assert result.isError, amount
        over = await client.call_tool("repay", {"asset": "USDT", "amount": "1000.01"})
        assert over.isError
        assert spot.wallets.spot.balance("USDT").free == D("4000")


async def test_isolated_account_is_separate_from_cross_over_mcp(tmp_path: Path) -> None:
    # The isolated BTCUSDT account opened by a transfer of USDT owes nothing in cross.
    spot = FakeSpot(Wallets({"USDT": D("5000")}))
    server = mcp_server(tmp_path, spot)
    async with create_connected_server_and_client_session(server) as client:
        await client.call_tool(
            "transfer_margin",
            {
                "asset": "USDT",
                "amount": "500",
                "direction": "to_margin",
                "mode": "ISOLATED",
                "symbol": "BTCUSDT",
            },
        )
        cross = await client.call_tool("get_margin_account", {})
        assert cross.structuredContent == {"owner": "cross", "open": False, "mode": "CROSS"}
