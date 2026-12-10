"""F28 phase A: the spot margin account, cross or isolated, as pure state.

Interest is charged per started hour. A loan open for elapsed time e is charged ceil(e / 1 h)
hour slots, each at the principal outstanding when the slot is reached. Commands and ticks call
accrue first, so a principal change never reaches back into earlier hours.

Margin level = value of the collateral / value of the debt (principal plus interest), both valued
at the prices given, in USDT. No debt means no level. Status: a level above the margin-call ratio
is OK; at or below it is a margin call; at or below the liquidation ratio, the account is
liquidated at the prices given (every collateral asset is sold, the debt is repaid, and the
liquidation fee is taken from what is left).

Every change goes through apply_command, so the live service and a backtest over a scripted
path run the same code.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum

from papertrading.domain.errors import shape_error
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.margin_errors import MarginErrorCode, margin_error
from papertrading.domain.exchange.margin_rules import MarginRules, Tier

HOUR_MS = 3_600_000
QUOTE = "USDT"
KIND_IN = "in"
KIND_OUT = "out"
KIND_BORROW = "borrow"
KIND_REPAY = "repay"
KIND_TICK = "tick"
COMMAND_KINDS = frozenset({KIND_IN, KIND_OUT, KIND_BORROW, KIND_REPAY, KIND_TICK})
_ZERO = Decimal("0")
_ONE = Decimal("1")
_DUST = Decimal("0.00000001")


class MarginStatus(StrEnum):
    OK = "ok"
    MARGIN_CALL = "margin_call"
    LIQUIDATION = "liquidation"


@dataclass(frozen=True, slots=True)
class MarginTerms:
    """What an account was opened with. Fixed for its life, so a rules edit does not change it."""

    mode: MarginMode
    leverage: int
    margin_call: Decimal
    liquidation: Decimal
    hourly_rate: Decimal
    liquidation_fee: Decimal
    symbol: str | None = None
    assets: tuple[str, ...] = ()

    def allows(self, asset: str) -> bool:
        return not self.assets or asset in self.assets


def terms_for(mode: MarginMode, tier: Tier, rules: MarginRules, symbol: str | None) -> MarginTerms:
    """The terms of a new account. An isolated account needs a USDT pair."""
    if mode is MarginMode.ISOLATED:
        if symbol is None or not symbol.endswith(QUOTE) or symbol == QUOTE:
            raise margin_error(
                MarginErrorCode.ASSET_NOT_ALLOWED,
                "Isolated margin needs a USDT pair, such as BTCUSDT.",
                "pass the symbol of a USDT pair, or use cross margin",
                "symbol",
            )
        assets = (symbol[: -len(QUOTE)], QUOTE)
    else:
        symbol, assets = None, ()
    return MarginTerms(
        mode=mode,
        leverage=tier.leverage,
        margin_call=tier.margin_call,
        liquidation=tier.liquidation,
        hourly_rate=rules.hourly_rate,
        liquidation_fee=rules.liquidation_fee,
        symbol=symbol,
        assets=assets,
    )


@dataclass(frozen=True, slots=True)
class Loan:
    principal: Decimal
    interest: Decimal
    opened: int  # ms
    charged: int  # hour slots charged so far


@dataclass(frozen=True, slots=True)
class Liquidation:
    proceeds: Decimal  # the collateral sold, in USDT
    debt: Decimal  # the debt repaid, in USDT
    fee: Decimal  # the liquidation fee: its rate times the debt
    returned: Decimal  # USDT left for the spot wallet
    shortfall: Decimal  # USDT the debt and fee exceed the proceeds by


@dataclass(frozen=True, slots=True)
class MarginAccount:
    terms: MarginTerms
    collateral: Mapping[str, Decimal] = field(default_factory=lambda: dict[str, Decimal]())
    loans: Mapping[str, Loan] = field(default_factory=lambda: dict[str, Loan]())
    interest_charged: Decimal = _ZERO
    min_level: Decimal | None = None  # the lowest level seen at a command or a tick
    liquidations: int = 0
    bad_debt: Decimal = _ZERO  # the shortfall of every liquidation so far, in USDT

    def assets_value(self, prices: Mapping[str, Decimal]) -> Decimal:
        return sum((_usd(a, q, prices) for a, q in self.collateral.items()), _ZERO)

    def debt_value(self, prices: Mapping[str, Decimal]) -> Decimal:
        return sum(
            (_usd(a, loan.principal + loan.interest, prices) for a, loan in self.loans.items()),
            _ZERO,
        )

    def level(self, prices: Mapping[str, Decimal]) -> Decimal | None:
        debt = self.debt_value(prices)
        if debt == _ZERO:
            return None
        return self.assets_value(prices) / debt

    def status(self, prices: Mapping[str, Decimal]) -> MarginStatus:
        level = self.level(prices)
        if level is None or level > self.terms.margin_call:
            return MarginStatus.OK
        if level <= self.terms.liquidation:
            return MarginStatus.LIQUIDATION
        return MarginStatus.MARGIN_CALL

    def accrue(self, now: int) -> "MarginAccount":
        loans: dict[str, Loan] = {}
        charged_total = self.interest_charged
        for asset, loan in self.loans.items():
            target = _slots(loan.opened, now)
            new_slots = target - loan.charged
            if new_slots > 0:
                charge = loan.principal * self.terms.hourly_rate * new_slots
                loan = replace(loan, interest=loan.interest + charge, charged=target)
                charged_total += charge
            loans[asset] = loan
        return replace(self, loans=loans, interest_charged=charged_total)

    def borrow(
        self, asset: str, amount: Decimal, now: int, prices: Mapping[str, Decimal]
    ) -> "MarginAccount":
        self._check_amount(asset, amount)
        acc = self.accrue(now)
        old = acc.loans.get(asset)
        loan = old if old is not None else Loan(_ZERO, _ZERO, now, 0)
        loans = dict(acc.loans)
        loans[asset] = replace(loan, principal=loan.principal + amount)
        new = replace(acc, loans=loans, collateral=_credit(acc.collateral, asset, amount))
        _check_level(new, prices, "borrow")
        return new

    def repay(
        self, asset: str, amount: Decimal, now: int, prices: Mapping[str, Decimal]
    ) -> "MarginAccount":
        _require_positive(amount)
        acc = self.accrue(now)
        loan = acc.loans.get(asset)
        if loan is None:
            raise margin_error(
                MarginErrorCode.NOT_BORROWED,
                f"Nothing is borrowed in {asset}.",
                "repay only an asset you owe",
                asset,
            )
        owed = loan.principal + loan.interest
        if amount > owed:
            raise margin_error(
                MarginErrorCode.REPAY_TOO_LARGE,
                f"Repay is more than the {owed:f} {asset} owed (principal plus interest).",
                "repay at most what is owed",
                "amount",
            )
        have = acc.collateral.get(asset, _ZERO)
        if amount > have:
            raise margin_error(
                MarginErrorCode.COLLATERAL_INSUFFICIENT,
                f"Repay needs {amount:f} {asset} in the margin account; {have:f} is there.",
                "transfer the asset into the margin account first",
                "amount",
            )
        interest_paid = min(amount, loan.interest)
        principal_left = loan.principal - (amount - interest_paid)
        interest_left = loan.interest - interest_paid
        loans = dict(acc.loans)
        if principal_left == _ZERO and interest_left == _ZERO:
            del loans[asset]
        else:
            loans[asset] = replace(loan, principal=principal_left, interest=interest_left)
        return replace(acc, loans=loans, collateral=_debit(acc.collateral, asset, amount))

    def transfer_in(self, asset: str, amount: Decimal, now: int) -> "MarginAccount":
        self._check_amount(asset, amount)
        acc = self.accrue(now)
        return replace(acc, collateral=_credit(acc.collateral, asset, amount))

    def transfer_out(
        self, asset: str, amount: Decimal, now: int, prices: Mapping[str, Decimal]
    ) -> "MarginAccount":
        self._check_amount(asset, amount)
        acc = self.accrue(now)
        have = acc.collateral.get(asset, _ZERO)
        if amount > have:
            raise margin_error(
                MarginErrorCode.COLLATERAL_INSUFFICIENT,
                f"Transfer needs {amount:f} {asset} in the margin account; {have:f} is there.",
                "transfer less",
                "amount",
            )
        new = replace(acc, collateral=_debit(acc.collateral, asset, amount))
        _check_level(new, prices, "transfer")
        return new

    def liquidate(self, prices: Mapping[str, Decimal]) -> tuple["MarginAccount", Liquidation]:
        proceeds = self.assets_value(prices)
        debt = self.debt_value(prices)
        fee = debt * self.terms.liquidation_fee
        net = proceeds - debt - fee
        record = Liquidation(proceeds, debt, fee, max(net, _ZERO), max(-net, _ZERO))
        bad = self.bad_debt + record.shortfall
        new = replace(
            self, collateral={}, loans={}, liquidations=self.liquidations + 1, bad_debt=bad
        )
        return new, record

    def max_borrow(self, asset: str, prices: Mapping[str, Decimal]) -> Decimal | None:
        """The most of `asset` that can be borrowed now and keep the level above the margin call.
        A borrow adds the same value to the collateral and to the debt, so the bound in USDT is
        (collateral - call x debt) / (call - 1). The bound is exclusive: borrowing exactly it is
        refused. None when the asset has no price; 0 when the account does not allow the asset."""
        if not self.terms.allows(asset):
            return _ZERO
        price = _ONE if asset == QUOTE else prices.get(asset)
        if price is None:
            return None
        call = self.terms.margin_call
        room = self.assets_value(prices) - call * self.debt_value(prices)
        value = max(room / (call - _ONE), _ZERO)
        return (value / price).quantize(_DUST, rounding=ROUND_DOWN)

    def trigger_price(
        self, asset: str, ratio: Decimal, prices: Mapping[str, Decimal]
    ) -> Decimal | None:
        """The price of `asset` at which the level reaches `ratio`, the other holdings fixed.
        None when the asset is not held (or is borrowed, or is USDT)."""
        qty = self.collateral.get(asset, _ZERO)
        if asset == QUOTE or qty <= _ZERO or asset in self.loans:
            return None
        debt = self.debt_value(prices)
        if debt == _ZERO:
            return None
        others = sum((_usd(a, q, prices) for a, q in self.collateral.items() if a != asset), _ZERO)
        return (ratio * debt - others) / qty

    def _check_amount(self, asset: str, amount: Decimal) -> None:
        _require_positive(amount)
        if not self.terms.allows(asset):
            pair = self.terms.symbol or "cross"
            raise margin_error(
                MarginErrorCode.ASSET_NOT_ALLOWED,
                f"{asset} is not in the {pair} margin account.",
                f"this account holds: {', '.join(self.terms.assets) or 'any asset'}",
                "asset",
            )


@dataclass(frozen=True, slots=True)
class MarginCommand:
    kind: str
    now: int
    asset: str = ""
    amount: Decimal = _ZERO
    prices: Mapping[str, Decimal] = field(default_factory=lambda: dict[str, Decimal]())


@dataclass(frozen=True, slots=True)
class Outcome:
    account: MarginAccount
    liquidation: Liquidation | None = None


def apply_command(acc: MarginAccount, cmd: MarginCommand) -> Outcome:
    """Apply one command at its time and prices. A liquidation due at those prices happens
    first and replaces the command, which is then not applied."""
    if cmd.kind not in COMMAND_KINDS:
        raise shape_error("kind", f"kind must be one of: {', '.join(sorted(COMMAND_KINDS))}")
    base = acc.accrue(cmd.now)
    if base.status(cmd.prices) is MarginStatus.LIQUIDATION:
        new, record = base.liquidate(cmd.prices)
        return Outcome(_seen(new, cmd.prices), record)
    new = _act(base, cmd)
    return Outcome(_seen(new, cmd.prices))


def _act(acc: MarginAccount, cmd: MarginCommand) -> MarginAccount:
    if cmd.kind == KIND_IN:
        return acc.transfer_in(cmd.asset, cmd.amount, cmd.now)
    if cmd.kind == KIND_OUT:
        return acc.transfer_out(cmd.asset, cmd.amount, cmd.now, cmd.prices)
    if cmd.kind == KIND_BORROW:
        return acc.borrow(cmd.asset, cmd.amount, cmd.now, cmd.prices)
    if cmd.kind == KIND_REPAY:
        return acc.repay(cmd.asset, cmd.amount, cmd.now, cmd.prices)
    return acc


def _seen(acc: MarginAccount, prices: Mapping[str, Decimal]) -> MarginAccount:
    level = acc.level(prices)
    if level is None or (acc.min_level is not None and acc.min_level <= level):
        return acc
    return replace(acc, min_level=level)


def _check_level(acc: MarginAccount, prices: Mapping[str, Decimal], action: str) -> None:
    if acc.status(prices) is MarginStatus.OK:
        return
    level = acc.level(prices)
    assert level is not None
    raise margin_error(
        MarginErrorCode.LEVEL_TOO_LOW,
        f"The {action} would leave the margin level at {level:f}, at or under the margin call.",
        "add collateral, or repay first",
        "amount",
    )


def _usd(asset: str, amount: Decimal, prices: Mapping[str, Decimal]) -> Decimal:
    if asset == QUOTE:
        return amount
    price = prices.get(asset)
    if price is None:
        raise margin_error(
            MarginErrorCode.PRICE_MISSING,
            f"No price for {asset}.",
            "pass the last price of the asset",
            asset,
        )
    return amount * price


def _slots(opened: int, now: int) -> int:
    elapsed = now - opened
    if elapsed <= 0:
        return 0
    return -(-elapsed // HOUR_MS)


def _credit(balances: Mapping[str, Decimal], asset: str, amount: Decimal) -> dict[str, Decimal]:
    out = dict(balances)
    out[asset] = out.get(asset, _ZERO) + amount
    return out


def _debit(balances: Mapping[str, Decimal], asset: str, amount: Decimal) -> dict[str, Decimal]:
    out = dict(balances)
    left = out.get(asset, _ZERO) - amount
    if left == _ZERO:
        out.pop(asset, None)
    else:
        out[asset] = left
    return out


def _require_positive(amount: Decimal) -> None:
    if amount <= _ZERO:
        raise shape_error("amount", "amount must be greater than 0")


def candle_step(acc: MarginAccount, asset: str, t: int, low: Decimal) -> Outcome:
    """One candle of a backtest: accrue interest to the candle's time and check the level at
    its worst price, the low of a held asset. A liquidation there happens as in apply_command."""
    return apply_command(acc, MarginCommand(KIND_TICK, t, asset, prices={asset: low}))
