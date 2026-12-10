"""F28 phase A: the spot margin account for the person and the LLM. One cross account, and one
isolated account per USDT pair. Each command is one journal row. When it moves funds (a transfer,
or the USDT a liquidation returns), the spot-wallet change is saved in the same transaction. An
account is rebuilt from its rows at start.

The pure rules are in domain/exchange/margin.py; this service loads the rules, reads the prices,
and saves."""

import json
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, Protocol

from papertrading.application.runs import finite_decimal
from papertrading.domain.errors import fmt_decimal, shape_error
from papertrading.domain.exchange.futures import MarginMode
from papertrading.domain.exchange.journal_codec import decode, encode
from papertrading.domain.exchange.margin import (
    KIND_BORROW,
    KIND_IN,
    KIND_OUT,
    KIND_REPAY,
    KIND_TICK,
    QUOTE,
    Liquidation,
    MarginAccount,
    MarginCommand,
    MarginStatus,
    MarginTerms,
    apply_command,
    terms_for,
)
from papertrading.domain.exchange.margin_errors import MarginErrorCode, margin_error
from papertrading.domain.exchange.margin_rules import MarginRules
from papertrading.domain.exchange.wallet import Wallets
from papertrading.domain.live.events import EventKind, FeedDraft, draft

JournalRow = tuple[int, str, str]
KIND_OPEN = "open"
DEFAULT_LEVERAGE = 3
KIND_COMMAND = "command"
LEDGER_TRANSFER = "margin_transfer"
LEDGER_LIQUIDATION = "margin_liquidation"
EVENT_SOURCE = "margin"


class SpotBook(Protocol):
    @property
    def wallets(self) -> Wallets: ...

    async def ensure_started(self) -> None: ...

    def write(self, kind: str, mutate: Callable[[], None]) -> None: ...

    def reload(self) -> None: ...


class MarginJournal(Protocol):
    def owners(self) -> list[str]: ...

    def load(self, owner: str) -> list[JournalRow]: ...

    def append(self, owner: str, rows: list[JournalRow]) -> None: ...


@dataclass(frozen=True, slots=True)
class MarginSpec:
    """Which account: the cross account, or the isolated account of a USDT pair."""

    mode: MarginMode
    leverage: int | None = None  # None: the leverage the account was opened with, else 3
    symbol: str | None = None

    def owner(self) -> str:
        return "cross" if self.mode is MarginMode.CROSS else f"isolated:{self.symbol}"


@dataclass(slots=True)
class _Book:
    account: MarginAccount
    seq: int  # the last journal seq of this account


def _encode_json(value: object) -> str:
    return json.dumps(encode(value))


def _terms_from(payload: str) -> MarginTerms:
    raw: dict[str, Any] = decode(json.loads(payload))
    return MarginTerms(
        mode=MarginMode(raw["mode"]),
        leverage=int(raw["leverage"]),
        margin_call=raw["margin_call"],
        liquidation=raw["liquidation"],
        hourly_rate=raw["hourly_rate"],
        liquidation_fee=raw["liquidation_fee"],
        symbol=raw["symbol"],
        assets=tuple(str(a) for a in raw["assets"]),
    )


def _command_from(payload: str) -> MarginCommand:
    raw: dict[str, Any] = decode(json.loads(payload))
    return MarginCommand(
        kind=str(raw["kind"]),
        now=int(raw["now"]),
        asset=str(raw["asset"]),
        amount=raw["amount"],
        prices=raw["prices"],
    )


def _fmt_opt(value: Decimal | None) -> str | None:
    return None if value is None else fmt_decimal(value)


def _spot_delta(cmd: MarginCommand, liquidation: Liquidation | None) -> dict[str, Decimal]:
    """The change to the spot wallet: a liquidation returns USDT; otherwise a transfer moves the
    asset (in: out of spot, out: back to spot)."""
    if liquidation is not None:
        return {QUOTE: liquidation.returned} if liquidation.returned > 0 else {}
    if cmd.kind == KIND_IN:
        return {cmd.asset: -cmd.amount}
    if cmd.kind == KIND_OUT:
        return {cmd.asset: cmd.amount}
    return {}


def _priced(acc: MarginAccount, prices: dict[str, Decimal]) -> bool:
    held = [*acc.collateral, *acc.loans]
    return all(a == QUOTE or a in prices for a in held)


class MarginService:
    def __init__(
        self,
        journal: MarginJournal,
        spot: SpotBook,
        transaction: Callable[[], AbstractContextManager[Any]],
        rules: Callable[[], MarginRules],
        price: Callable[[str], Decimal | None],
        clock: Callable[[], int],
        emit: Callable[[Sequence[FeedDraft]], None] | None = None,
    ) -> None:
        self._journal = journal
        self._spot = spot
        self._transaction = transaction
        self._rules = rules
        self._price = price
        self._clock = clock
        self._emit = emit
        self._books: dict[str, _Book] = {}

    async def start(self) -> None:
        """Rebuild every account from its journal rows."""
        for owner in self._journal.owners():
            book: _Book | None = None
            for seq, kind, payload in self._journal.load(owner):
                if kind == KIND_OPEN:
                    book = _Book(MarginAccount(_terms_from(payload)), seq)
                elif book is not None:
                    cmd = _command_from(payload)
                    book.account = apply_command(book.account, cmd).account
                    book.seq = seq
            if book is not None:
                self._books[owner] = book

    async def tick(self) -> None:
        """One periodic check of every open account at the last prices. Interest is journaled
        only when an hour is charged, so a restart replays the same charges; a liquidation or a
        margin call emits a feed event on its change of status."""
        await self._spot.ensure_started()
        now = self._clock()
        for owner, book in list(self._books.items()):
            self._tick_book(owner, book, now)

    def _tick_book(self, owner: str, book: _Book, now: int) -> None:
        acc = book.account
        prices = self._prices(acc, "")
        before = acc.status(prices)
        cmd = MarginCommand(KIND_TICK, now, prices=prices)
        outcome = apply_command(acc, cmd)
        after = outcome.account.status(prices)
        charged = outcome.account.interest_charged != acc.interest_charged
        if not charged and outcome.liquidation is None:
            self._notify(owner, before, after, None, now)
            return
        seq = book.seq + 1
        rows: list[JournalRow] = [(seq, KIND_COMMAND, _encode_json(asdict(cmd)))]
        delta = _spot_delta(cmd, outcome.liquidation)
        ledger = LEDGER_LIQUIDATION if outcome.liquidation is not None else LEDGER_TRANSFER
        self._persist(owner, rows, delta, ledger)
        self._books[owner] = _Book(outcome.account, seq)
        self._notify(owner, before, after, outcome.liquidation, now)

    def _notify(
        self,
        owner: str,
        before: MarginStatus,
        after: MarginStatus,
        liquidation: Liquidation | None,
        now: int,
    ) -> None:
        """A feed event on a liquidation (with its bad debt, if any), or on a change into the
        margin call."""
        if self._emit is None:
            return
        if liquidation is not None:
            message = f"Margin account {owner} was liquidated."
            if liquidation.shortfall > 0:
                message += f" Bad debt: {fmt_decimal(liquidation.shortfall)} USDT."
        elif before is after or after is MarginStatus.OK:
            return
        else:
            message = f"Margin account {owner} is at the margin call."
        event = draft(
            EventKind.RISK_STOP,
            now,
            EVENT_SOURCE,
            message,
            {"owner": owner, "status": str(after)},
        )
        self._emit([event])

    async def view(self, spec: MarginSpec) -> dict[str, Any]:
        await self._spot.ensure_started()
        book = self._books.get(spec.owner())
        if book is None:
            return {"owner": spec.owner(), "open": False, "mode": str(spec.mode)}
        acc = book.account.accrue(self._clock())
        return self._view(acc, self._prices(acc, ""), spec)

    async def transfer(
        self, spec: MarginSpec, asset: str, amount: Decimal, to_margin: bool
    ) -> dict[str, Any]:
        return await self._command(spec, KIND_IN if to_margin else KIND_OUT, asset, amount)

    async def borrow(self, spec: MarginSpec, asset: str, amount: Decimal) -> dict[str, Any]:
        return await self._command(spec, KIND_BORROW, asset, amount)

    async def repay(self, spec: MarginSpec, asset: str, amount: Decimal) -> dict[str, Any]:
        return await self._command(spec, KIND_REPAY, asset, amount)

    async def _command(
        self, spec: MarginSpec, kind: str, asset: str, amount: Decimal
    ) -> dict[str, Any]:
        await self._spot.ensure_started()
        amount = finite_decimal("amount", amount)
        if amount <= Decimal("0"):
            raise shape_error("amount", "amount must be greater than 0")
        owner = spec.owner()
        now = self._clock()
        book = self._books.get(owner)
        rows: list[JournalRow] = []
        if book is None:
            terms = self._terms(spec)
            account = MarginAccount(terms)
            seq = 1
            rows.append((seq, KIND_OPEN, _encode_json(asdict(terms))))
        else:
            self._check_leverage(book.account, spec)
            account, seq = book.account, book.seq
        cmd = MarginCommand(kind, now, asset, amount, self._prices(account, asset))
        outcome = apply_command(account, cmd)
        seq += 1
        rows.append((seq, KIND_COMMAND, _encode_json(asdict(cmd))))
        delta = _spot_delta(cmd, outcome.liquidation)
        ledger = LEDGER_LIQUIDATION if outcome.liquidation is not None else LEDGER_TRANSFER
        self._persist(owner, rows, delta, ledger)
        self._books[owner] = _Book(outcome.account, seq)
        return self._view(outcome.account.accrue(now), self._prices(outcome.account, ""), spec)

    def _persist(
        self, owner: str, rows: list[JournalRow], delta: dict[str, Decimal], ledger: str
    ) -> None:
        """Save the rows and, when funds move, the spot wallet, in one transaction."""
        wallets = self._spot.wallets

        def move() -> None:
            for held, change in delta.items():
                if change < 0:
                    wallets.spot.debit_free(held, -change)
                else:
                    wallets.spot.credit(held, change)

        try:
            with self._transaction():
                if delta:
                    self._spot.write(ledger, move)
                self._journal.append(owner, rows)
        except Exception:
            self._spot.reload()
            raise

    def _terms(self, spec: MarginSpec) -> MarginTerms:
        rules = self._rules()
        leverage = DEFAULT_LEVERAGE if spec.leverage is None else spec.leverage
        return terms_for(spec.mode, rules.tier(spec.mode, leverage), rules, spec.symbol)

    @staticmethod
    def _check_leverage(acc: MarginAccount, spec: MarginSpec) -> None:
        if spec.leverage is not None and acc.terms.leverage != spec.leverage:
            raise margin_error(
                MarginErrorCode.LEVERAGE_INVALID,
                f"This account was opened at {acc.terms.leverage}x.",
                "use the leverage the account was opened with",
                "leverage",
            )

    def _prices(self, acc: MarginAccount, asset: str) -> dict[str, Decimal]:
        out: dict[str, Decimal] = {}
        for held in {*acc.collateral, *acc.loans, asset}:
            if held != QUOTE:
                value = self._price(held)
                if value is not None:
                    out[held] = value
        return out

    def _view(
        self, acc: MarginAccount, prices: dict[str, Decimal], spec: MarginSpec
    ) -> dict[str, Any]:
        priced = _priced(acc, prices)
        level = acc.level(prices) if priced else None
        status = acc.status(prices) if priced else MarginStatus.OK
        borrowable = self._max_borrowable(acc, prices) if priced else {}
        triggers: dict[str, dict[str, str | None]] = {}
        for held in sorted(acc.collateral):
            call = acc.trigger_price(held, acc.terms.margin_call, prices)
            liq = acc.trigger_price(held, acc.terms.liquidation, prices)
            if call is not None or liq is not None:
                triggers[held] = {"margin_call": _fmt_opt(call), "liquidation": _fmt_opt(liq)}
        return {
            "owner": spec.owner(),
            "open": True,
            "mode": str(acc.terms.mode),
            "symbol": acc.terms.symbol,
            "leverage": acc.terms.leverage,
            "status": str(status),
            "level": _fmt_opt(level),
            "margin_call_level": fmt_decimal(acc.terms.margin_call),
            "liquidation_level": fmt_decimal(acc.terms.liquidation),
            "hourly_rate": fmt_decimal(acc.terms.hourly_rate),
            "liquidation_fee": fmt_decimal(acc.terms.liquidation_fee),
            "collateral": {a: fmt_decimal(q) for a, q in sorted(acc.collateral.items())},
            "loans": {
                a: {"principal": fmt_decimal(v.principal), "interest": fmt_decimal(v.interest)}
                for a, v in sorted(acc.loans.items())
            },
            "interest_charged": fmt_decimal(acc.interest_charged),
            "min_level": _fmt_opt(acc.min_level),
            "liquidations": acc.liquidations,
            "bad_debt": fmt_decimal(acc.bad_debt),
            "max_borrowable": borrowable,
            "trigger_prices": triggers,
        }

    def _max_borrowable(
        self, acc: MarginAccount, prices: dict[str, Decimal]
    ) -> dict[str, str | None]:
        """Per asset: the most that can be borrowed now. The assets are the pair of an isolated
        account, else the assets held or owed, and USDT. None where the asset has no price."""
        assets = acc.terms.assets or tuple(sorted({*acc.collateral, *acc.loans, QUOTE}))
        out: dict[str, str | None] = {}
        for asset in assets:
            known = dict(prices)
            if asset not in known and asset != QUOTE:
                price = self._price(asset)
                if price is not None:
                    known[asset] = price
            value = acc.max_borrow(asset, known)
            out[asset] = None if value is None else fmt_decimal(value)
        return out
