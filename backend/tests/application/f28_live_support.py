"""F28 phase B: fakes for the funding arbitrage live tests (the spot sub-wallet and the futures
owner) that charge the same fees as the bot numbers, with a real SQLite store. Hand numbers:
investment 1,000 USDT, 10% buffer, so 900 deployed; price 50,000 gives 0.018 BTC; spot fee 0.1%,
futures fee 0.05%; leverage 2, so the short's margin is 0.018 x 50,000 / 2 = 450."""

from collections.abc import Mapping
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.funding_arb_store import SqliteFundingArbStore
from papertrading.application.funding_arb_live import FundingArbLive
from papertrading.application.ports import MarkUpdate
from papertrading.bots.funding_arb import FundingArbSettings
from papertrading.domain.engine.settings import FundingPoint
from papertrading.domain.errors import DomainError, ErrorInfo

D = Decimal
HOUR = 3_600_000
EIGHT = 8 * HOUR
T0 = 1_800_000_000_000 // EIGHT * EIGHT
SYMBOL = "BTCUSDT"
OWNER_ID = "fa-test"
SETTINGS = FundingArbSettings()
ZERO = D(0)
PERIOD_RATE = D("0.0001")


class Clock:
    def __init__(self) -> None:
        self.now = T0 + 3 * 24 * HOUR

    def __call__(self) -> int:
        return self.now


class FakeRates:
    """Nine funding periods before now at `rate` each (the 3-day window)."""

    def __init__(self, clock: Clock, rate: Decimal = PERIOD_RATE) -> None:
        self.clock = clock
        self.rate = rate

    async def funding(self, symbol: str, start: int, end: int) -> list[FundingPoint]:
        now = self.clock.now
        return [FundingPoint(now - (k + 1) * EIGHT, self.rate) for k in range(9)]


class FakeSymbols:
    async def symbol_info(self, symbol: str) -> Any:
        return SimpleNamespace(
            base_asset="BTC",
            quote_asset="USDT",
            lot_size=SimpleNamespace(step_size=D("0.001")),
        )


class FakeSpot:
    """The paper spot account: the main USDT wallet and one sub-wallet per owner. Buys and sells
    at `px` with the spot fee in USDT, as the bot numbers count it."""

    def __init__(self, quote: Decimal, px: Decimal) -> None:
        self.main = quote
        self.sub: dict[str, dict[str, Decimal]] = {}
        self.px = px
        self.fee = SETTINGS.spot_taker
        self.refuse_buy = False
        self.attached: list[str] = []

    def unit(self, kind: str, mutate: Any, also: Any) -> None:
        mutate()
        also()

    def reserve(self, owner: str, asset: str, amount: Decimal) -> None:
        if amount > self.main:
            raise DomainError(ErrorInfo(code="insufficient_balance", message="no funds"))
        self.main -= amount
        self.sub[owner] = {asset: amount}

    def attach(self, owner: str) -> None:
        self.attached.append(owner)

    def restore(self, owner: str, balances: Mapping[str, Decimal]) -> None:
        self.sub[owner] = dict(balances)
        self.attach(owner)

    def balances(self, owner: str) -> dict[str, Decimal]:
        return dict(self.sub[owner])

    def release(self, owner: str) -> dict[str, Decimal]:
        moved = self.sub.pop(owner)
        self.main += moved.get("USDT", ZERO)
        return moved

    async def price(self, symbol: str) -> Decimal | None:
        return self.px

    async def buy(self, owner: str, symbol: str, quantity: Decimal) -> Decimal:
        if self.refuse_buy:
            raise DomainError(ErrorInfo(code="insufficient_balance", message="refused"))
        bal = self.sub[owner]
        bal["USDT"] -= quantity * self.px * (1 + self.fee)
        bal["BTC"] = bal.get("BTC", ZERO) + quantity
        return self.px

    async def sell(self, owner: str, symbol: str, quantity: Decimal) -> Decimal:
        bal = self.sub[owner]
        bal["BTC"] -= quantity
        bal["USDT"] += quantity * self.px * (1 - self.fee)
        return self.px

    async def sell_all(self, owner: str, symbol: str) -> tuple[Decimal, Decimal]:
        bal = self.sub[owner]
        qty = bal.get("BTC", ZERO)
        bal["BTC"] = ZERO
        bal["USDT"] += qty * self.px * (1 - self.fee)
        return qty, self.px


class FakeShort:
    """The futures account of each owner, funded from the futures wallet. Fees at 0.05%; funding
    is charged by `charge` as the futures service would (short x mark x rate, received)."""

    def __init__(self, free: Decimal, mark: Decimal) -> None:
        self.free = free
        self.mark_px = mark
        self.fee = SETTINGS.futures_taker
        self.margin: dict[str, Decimal] = {}
        self.short: dict[str, Decimal] = {}
        self.entry: dict[str, Decimal] = {}
        self.fundings_of: dict[str, list[Decimal]] = {}
        self.refuse_open = False
        self.hooks: list[Any] = []

    def fund(self, owner: str, amount: Decimal) -> None:
        if amount > self.free:
            raise DomainError(ErrorInfo(code="insufficient_balance", message="no margin"))
        self.free -= amount
        self.margin[owner] = self.margin.get(owner, ZERO) + amount

    def set_leverage(self, owner: str, symbol: str, leverage: int) -> None:
        return None

    async def open_short(self, owner: str, symbol: str, quantity: Decimal) -> None:
        if self.refuse_open:
            raise DomainError(ErrorInfo(code="insufficient_balance", message="refused"))
        self.free -= quantity * self.mark_px * self.fee
        self.short[owner] = self.short.get(owner, ZERO) + quantity
        self.entry[owner] = self.mark_px

    async def close_short(self, owner: str, symbol: str, quantity: Decimal) -> None:
        self.free -= quantity * self.mark_px * self.fee
        self.free += (self.entry[owner] - self.mark_px) * quantity
        self.short[owner] -= quantity

    def has_position(self, owner: str, symbol: str) -> bool:
        return self.short.get(owner, ZERO) > ZERO

    def mark(self, symbol: str) -> Decimal | None:
        return self.mark_px

    def fundings(self, owner: str) -> list[Decimal]:
        return list(self.fundings_of.get(owner, []))

    def release(self, owner: str) -> Decimal:
        if self.has_position(owner, SYMBOL):
            raise DomainError(ErrorInfo(code="order_shape", message="positions are open"))
        amount = self.margin.pop(owner, ZERO)
        self.free += amount
        return amount

    def add_on_mark(self, hook: Any) -> None:
        self.hooks.append(hook)

    # Test drivers: a funding charge, a liquidation, and a mark update to the hooks.

    def charge(self, owner: str, rate: Decimal) -> None:
        amount = self.short[owner] * self.mark_px * rate
        self.fundings_of.setdefault(owner, []).append(amount)
        self.free += amount

    def liquidate(self, owner: str) -> None:
        self.short.pop(owner, None)

    def emit(self, mark: Decimal) -> None:
        self.mark_px = mark
        for hook in self.hooks:
            hook(MarkUpdate(SYMBOL, mark, ZERO, 0))


def build(
    db: Database, spot: FakeSpot, short: FakeShort, clock: Clock, rate: Decimal = PERIOD_RATE
) -> FundingArbLive:
    return FundingArbLive(
        SqliteFundingArbStore(db),
        spot,
        short,
        FakeRates(clock, rate),
        FakeSymbols(),
        clock,
        new_id=lambda: OWNER_ID,
    )


def numbers_of(status: dict[str, Any]) -> dict[str, Decimal]:
    raw = status["bot_numbers"]
    return {key: D(str(raw[key])) for key in ("funding_collected", "basis_pnl", "fees", "net")}
