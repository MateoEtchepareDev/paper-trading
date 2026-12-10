"""F28 phase B tester: the funding arbitrage bot checked against hand numbers.

The fakes here are the tester's own (not the builder's), so the bot's arithmetic is checked
against numbers worked out by hand in the comments.

Fixtures used throughout:
- spot USDT 5,000 and futures USDT 10,000 at the start; price (spot and mark) 50,000.
- investment 1,000, buffer 10%, so 900 deployed, 0.018 BTC bought and shorted.
- spot taker 0.1%, futures taker 0.05%, leverage 2: short margin 0.018 x 50,000 / 2 = 450.
- open fees: spot 0.9 (900 x 0.1%), futures 0.45 (900 x 0.05%).
- 3-day rate before start: nine periods of 0.01%, so Positive Carry.
- liquidation price at entry 50,000: 50,000 x (1 + 0.995 / 2) = 74,875.
"""

from collections.abc import Callable, Mapping
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.funding_arb_store import SqliteFundingArbStore
from papertrading.application.funding_arb_live import FundingArbLive
from papertrading.application.ports import MarkUpdate
from papertrading.bots.funding_arb import (
    FundingArbSettings,
    build_steps,
    floor_to,
    history_rates,
    notional_limits,
    simulate_hedge,
)
from papertrading.bots.params import FUNDING_ARB, BotParamsError, validate_bot_params
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.errors import DomainError, ErrorInfo
from papertrading.domain.models import Candle

D = Decimal
ZERO = D(0)
HOUR = 3_600_000
PERIOD = 8 * HOUR
T0 = 1_800_000_000_000 // PERIOD * PERIOD
SYMBOL = "BTCUSDT"
OWNER = "fa-tester"
SPOT_TAKER = D("0.001")
FUTURES_TAKER = D("0.0005")
PERIOD_RATE = D("0.0001")
SETTINGS = FundingArbSettings()


class Clock:
    def __init__(self) -> None:
        self.now = T0 + 3 * 24 * HOUR

    def __call__(self) -> int:
        return self.now


class Rates:
    def __init__(self, clock: Clock, rate: Decimal) -> None:
        self._clock = clock
        self._rate = rate

    async def funding(self, symbol: str, start: int, end: int) -> list[FundingPoint]:
        now = self._clock.now
        return [FundingPoint(now - (k + 1) * PERIOD, self._rate) for k in range(9)]


class Symbols:
    async def symbol_info(self, symbol: str) -> Any:
        return SimpleNamespace(
            base_asset="BTC",
            quote_asset="USDT",
            lot_size=SimpleNamespace(step_size=D("0.001")),
        )


class Spot:
    """The paper spot account: the main USDT wallet and one sub-wallet per bot. Market buys and
    sells at `px`, with the spot taker fee in USDT. `fill_cap` makes a buy partial."""

    def __init__(self, main: Decimal, px: Decimal) -> None:
        self.main = main
        self.px = px
        self.sub: dict[str, dict[str, Decimal]] = {}
        self.fill_cap: Decimal | None = None
        self.refuse_buy = False

    def unit(self, kind: str, mutate: Callable[[], None], also: Callable[[], None]) -> None:
        mutate()
        also()

    def reserve(self, owner: str, asset: str, amount: Decimal) -> None:
        if amount > self.main:
            raise DomainError(ErrorInfo(code="insufficient_balance", message="no funds"))
        self.main -= amount
        self.sub[owner] = {asset: amount}

    def attach(self, owner: str) -> None:
        return None

    def restore(self, owner: str, balances: Mapping[str, Decimal]) -> None:
        self.sub[owner] = dict(balances)

    def balances(self, owner: str) -> dict[str, Decimal]:
        return dict(self.sub.get(owner, {}))

    def release(self, owner: str) -> dict[str, Decimal]:
        moved = self.sub.pop(owner)
        self.main += moved.get("USDT", ZERO)
        return moved

    async def price(self, symbol: str) -> Decimal | None:
        return self.px

    async def buy(self, owner: str, symbol: str, quantity: Decimal) -> Decimal:
        if self.refuse_buy:
            raise DomainError(ErrorInfo(code="insufficient_balance", message="spot refused"))
        filled = quantity if self.fill_cap is None else min(quantity, self.fill_cap)
        bal = self.sub[owner]
        bal["USDT"] -= filled * self.px * (1 + SPOT_TAKER)
        bal["BTC"] = bal.get("BTC", ZERO) + filled
        return self.px

    async def sell(self, owner: str, symbol: str, quantity: Decimal) -> Decimal:
        bal = self.sub[owner]
        bal["BTC"] -= quantity
        bal["USDT"] += quantity * self.px * (1 - SPOT_TAKER)
        return self.px

    async def sell_all(self, owner: str, symbol: str) -> tuple[Decimal, Decimal]:
        bal = self.sub[owner]
        qty = floor_to(bal.get("BTC", ZERO), D("0.001"))
        bal["BTC"] = bal.get("BTC", ZERO) - qty
        bal["USDT"] += qty * self.px * (1 - SPOT_TAKER)
        return qty, self.px


class Futures:
    """The futures account: a free balance, the margin per owner, and one short per owner.
    Opening and closing pay the futures taker fee; the close P&L goes to the free balance. A
    liquidation takes the loss from the margin, and the margin left is returned on release."""

    def __init__(self, free: Decimal, mark: Decimal) -> None:
        self.free = free
        self.mark_px = mark
        self.margin: dict[str, Decimal] = {}
        self.qty: dict[str, Decimal] = {}
        self.entry: dict[str, Decimal] = {}
        self.fundings_of: dict[str, list[Decimal]] = {}
        self.refuse_open = False
        self.hooks: list[Callable[[MarkUpdate], None]] = []

    def fund(self, owner: str, amount: Decimal) -> None:
        if amount > self.free:
            raise DomainError(ErrorInfo(code="insufficient_balance", message="no margin"))
        self.free -= amount
        self.margin[owner] = self.margin.get(owner, ZERO) + amount

    def set_leverage(self, owner: str, symbol: str, leverage: int) -> None:
        return None

    async def open_short(self, owner: str, symbol: str, quantity: Decimal) -> None:
        if self.refuse_open:
            raise DomainError(ErrorInfo(code="insufficient_balance", message="short refused"))
        self.free -= quantity * self.mark_px * FUTURES_TAKER
        self.qty[owner] = self.qty.get(owner, ZERO) + quantity
        self.entry[owner] = self.mark_px

    async def close_short(self, owner: str, symbol: str, quantity: Decimal) -> None:
        self.free -= quantity * self.mark_px * FUTURES_TAKER
        self.free += (self.entry[owner] - self.mark_px) * quantity
        self.qty[owner] -= quantity

    def has_position(self, owner: str, symbol: str) -> bool:
        return self.qty.get(owner, ZERO) > ZERO

    def mark(self, symbol: str) -> Decimal | None:
        return self.mark_px

    def fundings(self, owner: str) -> list[Decimal]:
        return list(self.fundings_of.get(owner, []))

    def release(self, owner: str) -> Decimal:
        if self.has_position(owner, SYMBOL):
            raise DomainError(ErrorInfo(code="order_shape", message="a position is open"))
        amount = self.margin.pop(owner, ZERO)
        self.free += amount
        return amount

    def add_on_mark(self, hook: Callable[[MarkUpdate], None]) -> None:
        self.hooks.append(hook)

    # Scripted events.

    def charge(self, owner: str, rate: Decimal) -> None:
        """A funding period: the short receives qty x mark x rate (negative = pays)."""
        amount = self.qty[owner] * self.mark_px * rate
        self.fundings_of.setdefault(owner, []).append(amount)
        self.free += amount

    def liquidate(self, owner: str, at: Decimal) -> None:
        """The exchange closes the short at `at`: the loss comes out of the margin."""
        pnl = (self.entry[owner] - at) * self.qty[owner]
        self.margin[owner] += pnl
        self.qty[owner] = ZERO

    def emit(self, mark: Decimal) -> None:
        self.mark_px = mark
        for hook in self.hooks:
            hook(MarkUpdate(SYMBOL, mark, ZERO, 0))


def make(
    path: Path,
    spot: Spot,
    fut: Futures,
    clock: Clock,
    rate: Decimal = PERIOD_RATE,
) -> FundingArbLive:
    return FundingArbLive(
        SqliteFundingArbStore(Database(path)),
        spot,
        fut,
        Rates(clock, rate),
        Symbols(),
        clock,
        new_id=lambda: OWNER,
    )


async def started(
    path: Path,
    spot: Spot,
    fut: Futures,
    clock: Clock,
    rate: Decimal = PERIOD_RATE,
) -> FundingArbLive:
    bot = make(path, spot, fut, clock, rate)
    await bot.start()
    return bot


def dec_numbers(status: Mapping[str, Any]) -> dict[str, Decimal]:
    raw = status["bot_numbers"]
    return {key: D(str(raw[key])) for key in ("funding_collected", "basis_pnl", "fees", "net")}


# 1. Money across a start, three funding periods and a stop.


async def test_money_over_three_periods_and_a_stop_reconciles_both_wallets(tmp_path: Path) -> None:
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    # Hand: the spot wallet is 5,000 - 1,000 reserved = 4,000 main, 99.1 in the sub-wallet
    # (1,000 - 900 - 0.9 fee), and 0.018 BTC. The futures wallet is 10,000 - 450 margin - 0.45 fee.
    fut.charge(OWNER, D("0.0001"))  # period 1 positive: +0.018 x 50,000 x 0.0001 = +0.09
    fut.charge(OWNER, D("-0.0002"))  # period 2 negative: -0.018 x 50,000 x 0.0002 = -0.18
    fut.charge(OWNER, ZERO)  # period 3 zero: 0
    # Stop with both prices at 51,000. Spot sells 0.018 x 51,000 = 918, fee 0.918.
    # The short closes at 51,000: P&L (50,000 - 51,000) x 0.018 = -18, fee 0.459.
    spot.px = D(51000)
    fut.emit(D(51000))
    status = await bot.stop(OWNER)
    assert status["status"] == "stopped"
    # Spot: 4,000 + (99.1 + 918 - 0.918) = 4,000 + 1,016.182 = 5,016.182.
    assert spot.main == D("5016.182")
    assert OWNER not in spot.sub
    # Futures: the open fee 0.45; the three periods net -0.09 (+0.09, -0.18, 0); the close P&L
    # -18 and close fee 0.459; the 450 margin comes back on release.
    # 10,000 - 0.45 - 0.09 - 18 - 0.459 = 9,981.001.
    assert fut.free == D("9981.001")
    numbers = dec_numbers(status)
    assert numbers["funding_collected"] == D("-0.09")
    # Basis: spot +918 - 900 = +18, futures -18, so 0.
    assert numbers["basis_pnl"] == ZERO
    # Fees: 0.9 + 0.45 + 0.918 + 0.459 = 2.727.
    assert numbers["fees"] == D("2.727")
    # Net: -0.09 + 0 - 2.727 = -2.817, and the two wallets moved by the same -2.817:
    # spot +16.182, futures -18.999.
    assert numbers["net"] == D("-2.817")
    assert (spot.main - D(5000)) + (fut.free - D(10000)) == numbers["net"]
    assert status["funding_periods"] == 3


# 2. Hedge integrity.


async def test_legs_are_equal_after_rounding_to_the_lot_step(tmp_path: Path) -> None:
    # Hand: 900 / 33,333.33 = 0.0270000090..., floored to the 0.001 step: 0.027 on both legs.
    clock = Clock()
    spot = Spot(D(5000), D("33333.33"))
    fut = Futures(D(10000), D("33333.33"))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    status = await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert status["status"] == "open"
    assert spot.sub[OWNER]["BTC"] == D("0.027")
    assert fut.qty[OWNER] == D("0.027")
    assert status["quantity"] == "0.027"


async def test_a_partial_spot_fill_shorts_only_the_floored_fill(tmp_path: Path) -> None:
    # Hand: the buy fills 0.0105 of 0.018, so the short is floor(0.0105, 0.001) = 0.010.
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    spot.fill_cap = D("0.0105")
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    status = await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert status["status"] == "open"
    assert fut.qty[OWNER] == D("0.010")
    assert status["quantity"] == "0.010"


async def test_a_partial_spot_fill_leaves_no_unhedged_spot(tmp_path: Path) -> None:
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    spot.fill_cap = D("0.0105")
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    # Spot holds 0.0105 and the short is 0.010: the 0.0005 spot is naked. Expect them equal.
    assert spot.sub[OWNER]["BTC"] == fut.qty[OWNER]


async def test_a_partial_fill_numbers_match_the_hedged_quantity(tmp_path: Path) -> None:
    # Hand: spot bought 0.0105 and shorted 0.010 (500 at 50,000). Flat stop at 50,000: the spot
    # sale of 0.010 gives 500, so the spot P&L is 500 - 500 = 0 and the basis is 0.
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    spot.fill_cap = D("0.0105")
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    status = await bot.stop(OWNER)
    assert dec_numbers(status)["basis_pnl"] == ZERO


async def test_a_short_refused_at_start_sells_the_spot_leg_and_leaves_no_naked_leg(
    tmp_path: Path,
) -> None:
    # Hand: the buy of 900 costs 900.9 (fee 0.9): sub USDT 99.1, BTC 0.018. Refused short: the
    # spot sells 0.018 at 50,000 for 900, fee 0.9, so the sub USDT is 998.2 and it returns to main:
    # 4,000 + 998.2 = 4,998.20. The margin of 450 is funded and then released: futures 10,000.
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    fut = Futures(D(10000), D(50000))
    fut.refuse_open = True
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    with pytest.raises(DomainError):
        await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    status = await bot.status(OWNER)
    assert status is not None
    assert status["status"] == "stopped"
    assert status["reason"] == "short refused: insufficient_balance"
    assert spot.main == D("4998.20")
    assert OWNER not in spot.sub
    assert not fut.has_position(OWNER, SYMBOL)
    assert fut.free == D(10000)
    assert OWNER not in fut.margin


async def test_a_refused_short_numbers_reconcile_to_the_spot_wallet(tmp_path: Path) -> None:
    # Hand: the round trip of 900 costs 0.9 + 0.9 = 1.80 in fees. Net = -1.80, the spot
    # wallet change (4,998.20 - 5,000).
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    fut = Futures(D(10000), D(50000))
    fut.refuse_open = True
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    with pytest.raises(DomainError):
        await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    numbers = dec_numbers(await bot.status(OWNER) or {})
    assert numbers["fees"] == D("1.80")
    assert numbers["net"] == D("-1.80")


async def test_a_spot_refused_at_start_leaves_nothing_open(tmp_path: Path) -> None:
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    spot.refuse_buy = True
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    with pytest.raises(DomainError):
        await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    status = await bot.status(OWNER)
    assert status is not None
    assert status["status"] == "stopped"
    assert status["reason"] == "spot refused: insufficient_balance"
    assert spot.main == D(5000)
    assert OWNER not in fut.margin
    assert fut.free == D(10000)


async def test_a_zero_spot_fill_does_not_open_a_bot(tmp_path: Path) -> None:
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    spot.fill_cap = ZERO
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    status = await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert status["status"] != "open"


# 3. A liquidation of the futures leg closes the spot leg; the numbers show the loss.


async def test_a_futures_liquidation_closes_the_spot_leg_and_shows_the_loss(tmp_path: Path) -> None:
    # Hand: the short is closed at 74,875. Its loss (50,000 - 74,875) x 0.018 = -447.75 comes out
    # of the 450 margin, leaving 2.25. Spot sells 0.018 at 74,875 = 1,347.75, fee 1.34775.
    # Spot wallet: 4,000 + (99.1 + 1,347.75 - 1.34775) = 5,445.50225.
    # Futures wallet: 10,000 - 0.45 open fee - 450 + 2.25 returned = 9,551.80.
    # Bot numbers: spot +447.75 and futures -447.75 give basis 0; fees 0.9 + 0.45 + 1.34775
    # = 2.69775; net -2.69775, which equals the wallets' change: +445.50225 - 448.20.
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    spot.px = D(74875)
    fut.liquidate(OWNER, D(74875))
    fut.emit(D(74875))
    await bot.close()
    status = await bot.status(OWNER)
    assert status is not None
    assert status["status"] == "liquidated"
    assert spot.main == D("5445.50225")
    assert OWNER not in spot.sub
    assert fut.free == D("9551.80")
    numbers = dec_numbers(status)
    assert numbers["basis_pnl"] == ZERO
    assert numbers["fees"] == D("2.69775")
    assert numbers["net"] == D("-2.69775")
    assert (spot.main - D(5000)) + (fut.free - D(10000)) == numbers["net"]


# 4. A restart across a funding time.


async def test_a_restart_charges_funding_once_and_restores_legs_and_reserves(
    tmp_path: Path,
) -> None:
    clock = Clock()
    path = tmp_path / "db.sqlite"
    spot = Spot(D(5000), D(50000))
    fut = Futures(D(10000), D(50000))
    before = await started(path, spot, fut, clock)
    await before.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    # A funding period settles while the bot is down: 0.018 x 50,000 x 0.0001 = +0.09.
    fut.charge(OWNER, PERIOD_RATE)
    after = make(path, spot, fut, clock)
    assert await after.start() == [OWNER]
    status = await after.status(OWNER)
    assert status is not None
    assert status["status"] == "open"
    # One period, charged once: the restart adds no funding.
    assert status["funding_periods"] == 1
    assert D(status["funding_collected"]) == D("0.09")
    assert len(fut.fundings_of[OWNER]) == 1
    # Legs and reserves restored: sub-wallet 99.1 USDT and 0.018 BTC, short 0.018, margin 450.
    assert spot.sub[OWNER] == {"USDT": D("99.1"), "BTC": D("0.018")}
    assert fut.qty[OWNER] == D("0.018")
    assert fut.margin[OWNER] == D(450)
    # The second period after the restart: total 0.18 over two periods.
    fut.charge(OWNER, PERIOD_RATE)
    status = await after.status(OWNER)
    assert status is not None
    assert status["funding_periods"] == 2
    assert D(status["funding_collected"]) == D("0.18")
    stopped = await after.stop(OWNER)
    # Spot: 4,000 + 998.2 = 4,998.20. Futures: 10,000 - 0.9 (two fees) + 0.18 = 9,999.28.
    assert spot.main == D("4998.20")
    assert fut.free == D("9999.28")
    # Numbers: funding 0.18, basis 0, fees 0.9 + 0.45 + 0.9 + 0.45 = 2.70, net -2.52 (the
    # wallets: spot -1.80 and futures -0.72).
    numbers = dec_numbers(stopped)
    assert numbers["funding_collected"] == D("0.18")
    assert numbers["fees"] == D("2.70")
    assert numbers["net"] == D("-2.52")


async def test_a_restart_while_waiting_keeps_the_reserve_and_opens_on_the_tick(
    tmp_path: Path,
) -> None:
    # Hand: the mark 49,900 is -0.2% against the -0.1% target, so it waits. Reserve 1,000 USDT.
    clock = Clock()
    path = tmp_path / "db.sqlite"
    spot = Spot(D(5000), D(50000))
    fut = Futures(D(10000), D(49900))
    before = await started(path, spot, fut, clock)
    status = await before.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert status["status"] == "waiting"
    assert spot.main == D(4000)
    assert spot.sub[OWNER] == {"USDT": D(1000)}
    # The mark moves to 49,960: -40 / 50,000 = -0.08%, which is above -0.1%: it opens.
    fut.mark_px = D(49960)
    after = make(path, spot, fut, clock)
    assert await after.start() == [OWNER]
    status = await after.status(OWNER)
    assert status is not None
    assert status["status"] == "waiting"
    assert spot.sub[OWNER] == {"USDT": D(1000)}
    await after.tick()
    status = await after.status(OWNER)
    assert status is not None
    assert status["status"] == "open"
    # 900 bought at 50,000 with its 0.9 fee: 99.1 USDT left, 0.018 BTC.
    assert spot.sub[OWNER] == {"USDT": D("99.1"), "BTC": D("0.018")}
    assert fut.qty[OWNER] == D("0.018")


# 5. The settings boundaries.


def params(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {"symbol": "BTCUSDT", "investment": "1000"}
    base.update(changes)
    return base


@pytest.mark.parametrize(
    ("leverage", "accepted"),
    [(1, True), (20, True), ("2", True), (0, False), (21, False), ("2.5", False), (True, False)],
)
def test_leverage_boundaries(leverage: object, accepted: bool) -> None:
    if accepted:
        values = validate_bot_params(FUNDING_ARB, params(leverage=leverage))
        assert values["leverage"] == int(str(leverage))
    else:
        with pytest.raises(BotParamsError):
            validate_bot_params(FUNDING_ARB, params(leverage=leverage))


@pytest.mark.parametrize(
    ("buffer", "accepted"),
    [("0", True), ("90", True), ("90.01", False), ("-0.01", False), ("100", False)],
)
def test_buffer_boundaries(buffer: str, accepted: bool) -> None:
    if accepted:
        assert validate_bot_params(FUNDING_ARB, params(buffer_pct=buffer))["buffer_pct"] == D(
            buffer
        )
    else:
        with pytest.raises(BotParamsError):
            validate_bot_params(FUNDING_ARB, params(buffer_pct=buffer))


@pytest.mark.parametrize(
    ("investment", "accepted"),
    [("0.00000001", True), ("0", False), ("-1", False)],
)
def test_investment_boundaries(investment: str, accepted: bool) -> None:
    if accepted:
        validate_bot_params(FUNDING_ARB, params(investment=investment))
    else:
        with pytest.raises(BotParamsError):
            validate_bot_params(FUNDING_ARB, params(investment=investment))


@pytest.mark.parametrize(
    ("spread", "accepted"),
    [("-5", True), ("5", True), ("-5.01", False), ("5.01", False)],
)
def test_spread_boundaries(spread: str, accepted: bool) -> None:
    if accepted:
        validate_bot_params(FUNDING_ARB, params(entry_spread=spread, exit_spread=spread))
    else:
        with pytest.raises(BotParamsError):
            validate_bot_params(FUNDING_ARB, params(entry_spread=spread))


@pytest.mark.parametrize(
    "value",
    ["NaN", "nan", "Infinity", "-Infinity", "inf", float("nan"), float("inf"), float("-inf")],
)
@pytest.mark.parametrize("field", ["investment", "buffer_pct", "entry_spread", "exit_spread"])
def test_non_finite_numbers_are_refused(field: str, value: object) -> None:
    with pytest.raises(BotParamsError):
        validate_bot_params(FUNDING_ARB, params(**{field: value}))


def test_the_defaults_and_the_usdt_pair_rule() -> None:
    values = validate_bot_params(FUNDING_ARB, params())
    # Defaults: buffer 10, leverage 2, spreads -0.1 (the simulator takes -0.001).
    assert values["buffer_pct"] == D(10)
    assert values["leverage"] == 2
    assert values["entry_spread"] == D("-0.1")
    with pytest.raises(BotParamsError):
        validate_bot_params(FUNDING_ARB, params(symbol="BTCETH"))


def test_notional_limits_by_hand() -> None:
    # Minimum: 2.5 x max(5, 10) = 25 USDT. Maximum: 40,000,000 x 0.1 = 4,000,000 USDT.
    assert notional_limits(D(40_000_000), D(5), D(10), SETTINGS) == (D(25), D(4_000_000))


async def test_a_start_below_the_minimum_notional_is_refused(tmp_path: Path) -> None:
    clock = Clock()
    spot = Spot(D(5000), D(50000))
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    try:
        await bot.start_bot(SYMBOL, D(1), 2, SETTINGS)
    except DomainError:
        return
    raise AssertionError("an investment of 1 USDT (0.9 deployed) was accepted")


async def test_a_start_above_the_notional_maximum_is_refused(tmp_path: Path) -> None:
    clock = Clock()
    spot = Spot(D(10_000_000), D(50000))
    fut = Futures(D(10_000_000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    try:
        await bot.start_bot(SYMBOL, D(5_000_000), 2, SETTINGS)
    except DomainError:
        return
    raise AssertionError("a 4,500,000 USDT deployment was accepted")


# 6. Backtest and live on the same scripted prices.


async def test_backtest_and_live_agree_on_the_same_scripted_prices(tmp_path: Path) -> None:
    # Four hourly points. Spot and mark: (50,000, 50,000), (50,100, 50,200), (49,900, 49,950),
    # (49,900, 49,950). Funding: 0.01% at hour 1 and 0.02% at hour 2 (the candle's bucket).
    # Hand: open 0.018 at 50,000 (fees 0.9 + 0.45 = 1.35). Funding 0.018 x 50,200 x 0.0001 =
    # 0.09036 and 0.018 x 49,950 x 0.0002 = 0.17982, a total of 0.27018. Stop at hour 3: spot
    # sells 0.018 x 49,900 = 898.2 (fee 0.8982); the short closes at 49,950 with fee 0.44955 and a
    # P&L of +0.9. Spot P&L 898.2 - 900 = -1.8, so basis -0.9. Fees 2.69775. Net
    # 0.27018 - 0.9 - 2.69775 = -3.32757.
    spot_closes = [50000, 50100, 49900, 49900]
    mark_closes = [50000, 50200, 49950, 49950]
    spot_candles = [
        Candle(t=T0 + i * HOUR, o=c, h=c, l=c, c=c, v=1.0) for i, c in enumerate(spot_closes)
    ]
    marks = {
        T0 + i * HOUR: Candle(t=T0 + i * HOUR, o=c, h=c, l=c, c=c, v=1.0)
        for i, c in enumerate(mark_closes)
    }
    funding = [
        FundingPoint(T0 + HOUR, D("0.0001")),
        FundingPoint(T0 + 2 * HOUR, D("0.0002")),
    ]
    steps = build_steps(spot_candles, marks, funding, HOUR)
    sim = simulate_hedge(
        steps,
        history_rates(
            [FundingPoint(T0 - (k + 1) * PERIOD, PERIOD_RATE) for k in range(9)], T0
        ),
        D(1000),
        SETTINGS,
        lot_step=D("0.001"),
        stop_at=3,
        step_ms=HOUR,
    )
    assert sim.numbers is not None
    sim_numbers = {
        "funding_collected": sim.numbers.funding_collected,
        "basis_pnl": sim.numbers.basis_pnl,
        "fees": sim.numbers.fees,
        "net": sim.numbers.net,
    }
    assert sim_numbers == {
        "funding_collected": D("0.27018"),
        "basis_pnl": D("-0.9"),
        "fees": D("2.69775"),
        "net": D("-3.32757"),
    }

    clock = Clock()
    spot = Spot(D(5000), D(50000))
    fut = Futures(D(10000), D(50000))
    bot = await started(tmp_path / "db.sqlite", spot, fut, clock)
    status = await bot.start_bot(SYMBOL, D(1000), 2, SETTINGS)
    assert status["status"] == "open"
    spot.px = D(50100)
    fut.emit(D(50200))
    fut.charge(OWNER, D("0.0001"))
    spot.px = D(49900)
    fut.emit(D(49950))
    fut.charge(OWNER, D("0.0002"))
    live = dec_numbers(await bot.stop(OWNER))
    assert live == sim_numbers
