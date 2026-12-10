"""F28 margin account for the person and the LLM: the cross account, or the isolated account of a
USDT pair. Each account is an owner with its own journal: every change is one row, and an account
is rebuilt from its rows at start.

The cross account's cash is its own wallet, like the futures wallet. Transfers move it from and to
the spot wallet, and a borrow credits it. Its live orders match on the book stream against that
wallet (an `Account` on it), with auto-borrow before a placement. A change that moves funds saves
the spot wallet in the same transaction as its rows (PaperBook.write).

The pure rules are in domain/exchange/margin.py; this service loads the rules, reads the prices,
and saves."""

import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal
from typing import Any, Protocol

from papertrading.application.runs import finite_decimal
from papertrading.domain.errors import (
    fmt_decimal,
    insufficient_balance_error,
    shape_error,
)
from papertrading.domain.exchange.account import Account, lock_for
from papertrading.domain.exchange.book_matcher import TrailState
from papertrading.domain.exchange.fees import FeeSchedule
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
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.exchange.wallet import Wallet, Wallets
from papertrading.domain.live.events import EventKind, FeedDraft, draft
from papertrading.domain.models import Balance, Order, OrderRequest

JournalRow = tuple[int, str, str]
KIND_OPEN = "open"
KIND_COMMAND = "command"
KIND_ORDER = "order"
DEFAULT_LEVERAGE = 3
LEDGER_TRANSFER = "margin_transfer"
LEDGER_LIQUIDATION = "margin_liquidation"
EVENT_SOURCE = "margin"
_ZERO = Decimal("0")


class SpotBook(Protocol):
    @property
    def wallets(self) -> Wallets: ...

    async def ensure_started(self) -> None: ...

    def write(self, kind: str, mutate: Callable[[], None]) -> None: ...

    def reload(self) -> None: ...


class PriceWatch(Protocol):
    """The spot live matcher's watch: a pair is streamed while a margin account holds or owes its
    asset, so the last price of the asset is known."""

    async def watch(self, symbol: str) -> None: ...

    async def unwatch(self, symbol: str) -> None: ...

    async def wait_for_fresh_book(self, symbol: str, since: int) -> object: ...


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


CROSS = MarginSpec(MarginMode.CROSS)


@dataclass(frozen=True, slots=True)
class _Entry:
    """One change of an account: a pure command, or a step of the live orders. `body` is what
    the journal row holds (encoded), and what replay runs again."""

    kind: str
    body: dict[str, Any]


@dataclass(slots=True)
class _Book:
    account: MarginAccount
    seq: int  # the last journal seq of this account
    wallet: Wallet
    orders: Account | None  # the live matcher on the wallet; None when no symbols are loaded
    triggered: set[int] = field(default_factory=set)
    trails: dict[int, TrailState] = field(default_factory=dict)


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


def _command_of(body: Mapping[str, Any]) -> MarginCommand:
    return MarginCommand(
        kind=str(body["kind"]),
        now=int(body["now"]),
        asset=str(body["asset"]),
        amount=body["amount"],
        prices=body["prices"],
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


def _cash(acc: MarginAccount, wallet: Wallet) -> MarginAccount:
    """The account with its collateral read from its wallet: free plus locked per asset."""
    return replace(acc, collateral={b.asset: b.total for b in wallet.balances()})


def _move(wallet: Wallet, cmd: MarginCommand) -> None:
    """The wallet change of a command that was applied (not replaced by a liquidation)."""
    if cmd.kind in (KIND_IN, KIND_BORROW):
        wallet.credit(cmd.asset, cmd.amount)
    elif cmd.kind in (KIND_OUT, KIND_REPAY):
        wallet.debit_free(cmd.asset, cmd.amount)


def _priced(acc: MarginAccount, prices: dict[str, Decimal]) -> bool:
    held = [*acc.collateral, *acc.loans]
    return all(a == QUOTE or a in prices for a in held)


def _held_assets(acc: MarginAccount) -> set[str]:
    """The assets the account holds (a balance above 0) or owes (principal or interest)."""
    held = {a for a, q in acc.collateral.items() if q > _ZERO}
    return held | {a for a, v in acc.loans.items() if v.principal > _ZERO or v.interest > _ZERO}


def _unpriced(acc: MarginAccount, asset: str, prices: dict[str, Decimal]) -> list[str]:
    """The assets the command needs a price for (held, and the one moved) that have none."""
    needed = {*_held_assets(acc), asset}
    return sorted(a for a in needed if a != QUOTE and a not in prices)


def encode_trails(trails: Mapping[int, TrailState]) -> dict[str, dict[str, Any]]:
    return {
        str(order_id): {"active": t.active, "extreme": t.extreme, "ref": t.ref}
        for order_id, t in trails.items()
    }


def _decode_trails(raw: Mapping[str, Mapping[str, Any]]) -> dict[int, TrailState]:
    return {
        int(order_id): TrailState(bool(t["active"]), Decimal(t["extreme"]), Decimal(t["ref"]))
        for order_id, t in raw.items()
    }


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
        symbols: Callable[[], Awaitable[Mapping[str, SymbolInfo]]] | None = None,
        fees: FeeSchedule | None = None,
        prices: PriceWatch | None = None,
    ) -> None:
        self._journal = journal
        self._spot = spot
        self._transaction = transaction
        self._rules = rules
        self._price = price
        self._clock = clock
        self._emit = emit
        self._symbol_source = symbols
        self._symbols: dict[str, SymbolInfo] | None = None
        self._fees = fees or FeeSchedule()
        self._books: dict[str, _Book] = {}
        self._prices_port = prices
        self._watched: set[str] = set()

    async def start(self) -> None:
        """Load the symbols (for live orders) and rebuild every account from its journal rows."""
        if self._symbol_source is not None:
            self._symbols = dict(await self._symbol_source())
        for owner in self._journal.owners():
            book = self._replay(owner)
            if book is not None:
                self._books[owner] = book
        await self.sync_watches()

    # --- time and ticks --------------------------------------------------------------------

    async def tick(self) -> None:
        """One periodic check of every open account at the last prices. Interest is journaled
        only when an hour is charged, and a liquidation (which also cancels the live orders) is
        journaled when it happens, so a restart replays the same changes."""
        await self._spot.ensure_started()
        await self.sync_watches()
        now = self._clock()
        for owner in list(self._books):
            self._tick_book(owner, now)

    def _tick_book(self, owner: str, now: int) -> None:
        book = self._books[owner]
        acc = _cash(book.account, book.wallet)
        prices = self._prices(acc)
        if not _priced(acc, prices):
            return
        before = acc.status(prices)
        charged = acc.accrue(now).interest_charged != acc.interest_charged
        if not charged and before is not MarginStatus.LIQUIDATION:
            self._notify(owner, before, before, None, now)
            return
        cmd = MarginCommand(KIND_TICK, now, prices=prices)
        liquidation = self._change(owner, [_Entry(KIND_COMMAND, asdict(cmd))])[0]
        after = self._status(owner, prices)
        self._notify(owner, before, after, liquidation, now)

    def _status(self, owner: str, prices: dict[str, Decimal]) -> MarginStatus:
        book = self._books[owner]
        return _cash(book.account, book.wallet).status(prices)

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

    # --- reads -----------------------------------------------------------------------------

    async def view(self, spec: MarginSpec) -> dict[str, Any]:
        await self._spot.ensure_started()
        owner = spec.owner()
        if owner not in self._books:
            return {"owner": owner, "open": False, "mode": str(spec.mode)}
        return self._view_of(owner, spec)

    def _view_of(self, owner: str, spec: MarginSpec) -> dict[str, Any]:
        book = self._books[owner]
        acc = _cash(book.account, book.wallet).accrue(self._clock())
        return self._view(acc, self._prices(acc), spec)

    async def balances(self, spec: MarginSpec) -> list[Balance]:
        """The account's wallet: free and locked per asset."""
        await self._spot.ensure_started()
        book = self._books.get(spec.owner())
        return [] if book is None else book.wallet.balances()

    def orders_of(self, spec: MarginSpec) -> Account | None:
        """The live matcher's account of the owner: its orders and fills. None before the account
        exists or when no symbols are loaded."""
        book = self._books.get(spec.owner())
        return None if book is None else book.orders

    def triggered_of(self, spec: MarginSpec) -> frozenset[int]:
        book = self._books.get(spec.owner())
        return frozenset() if book is None else frozenset(book.triggered)

    def trails_of(self, spec: MarginSpec) -> dict[int, TrailState]:
        book = self._books.get(spec.owner())
        return {} if book is None else dict(book.trails)

    def symbol_info(self, symbol: str) -> SymbolInfo:
        if self._symbols is None or symbol not in self._symbols:
            raise shape_error("symbol", f"{symbol} is not a symbol of the exchange")
        return self._symbols[symbol]

    def symbol_map(self) -> dict[str, SymbolInfo]:
        if self._symbols is None:
            raise margin_error(
                MarginErrorCode.LIVE_UNAVAILABLE,
                "Live margin orders are not available: no symbols are loaded.",
                "start the app with its market data",
                None,
            )
        return self._symbols

    def price_snapshot(self, spec: MarginSpec, extra: Iterable[str]) -> dict[str, Decimal]:
        """The prices of the account's assets and of `extra`, as the journal keeps them."""
        book = self._books.get(spec.owner())
        acc = MarginAccount(self._terms(spec)) if book is None else _cash(book.account, book.wallet)
        return self._prices(acc, *extra)

    # --- commands --------------------------------------------------------------------------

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
        if amount <= _ZERO:
            raise shape_error("amount", "amount must be greater than 0")
        owner = spec.owner()
        book = self._books.get(owner)
        terms = None
        if book is None:
            terms = self._terms(spec)
            acc = MarginAccount(terms)
        else:
            self._check_leverage(book.account, spec)
            acc = _cash(book.account, book.wallet)
        try:
            prices = await self._priced_for(acc, asset)
            cmd = MarginCommand(kind, self._clock(), asset, amount, prices)
            self._change(owner, [_Entry(KIND_COMMAND, asdict(cmd))], terms)
        finally:
            await self.sync_watches()
        return self._view_of(owner, spec)

    async def _priced_for(self, acc: MarginAccount, asset: str) -> dict[str, Decimal]:
        """The prices a command needs. A missing one gets a single wait for the stream's fresh
        book; still missing, the command is refused (the margin level cannot be checked)."""
        prices = self._prices(acc, asset)
        if acc.terms.assets and asset not in acc.terms.assets:
            return prices  # the account refuses the asset itself
        missing = _unpriced(acc, asset, prices)
        if not missing:
            return prices
        port = self._prices_port
        if port is not None:
            now = self._clock()
            for held in missing:
                symbol = self._pair(held)
                if symbol is not None:
                    await self._watch(symbol)
                    await port.wait_for_fresh_book(symbol, now)
        prices = self._prices(acc, asset)
        still = _unpriced(acc, asset, prices)
        if still:
            raise margin_error(
                MarginErrorCode.PRICE_UNAVAILABLE,
                f"No price for {', '.join(still)}: the margin level cannot be checked.",
                "wait a few seconds for the price stream, then try again",
                still[0],
            )
        return prices

    def _pair(self, asset: str) -> str | None:
        """The USDT pair of an asset, when the exchange lists it."""
        symbol = f"{asset}{QUOTE}"
        if self._symbols is not None and symbol not in self._symbols:
            return None
        return symbol

    async def _watch(self, symbol: str) -> None:
        port = self._prices_port
        if port is None or symbol in self._watched:
            return
        await port.watch(symbol)
        self._watched.add(symbol)

    async def sync_watches(self) -> None:
        """Watch the pair of every asset that any account holds or owes, and release the pairs no
        account needs now (a balance back at 0)."""
        port = self._prices_port
        if port is None:
            return
        wanted = {
            symbol
            for book in self._books.values()
            for asset in _held_assets(_cash(book.account, book.wallet))
            if (symbol := self._pair(asset)) is not None
        }
        for symbol in sorted(wanted - self._watched):
            await self._watch(symbol)
        for symbol in sorted(self._watched - wanted):
            await port.unwatch(symbol)
            self._watched.discard(symbol)

    def order_step(self, spec: MarginSpec, op: str, args: dict[str, Any]) -> Any:
        """One step of the live orders (place, cancel, fill, expire, trigger, trails): journaled
        and applied as one change. The account is opened on its first order."""
        owner = spec.owner()
        terms = None if owner in self._books else self._terms(spec)
        return self._change(owner, [_Entry(KIND_ORDER, {"op": op, "args": args})], terms)[0]

    # --- the change of one account ---------------------------------------------------------

    def _change(
        self, owner: str, entries: Sequence[_Entry], terms: MarginTerms | None = None
    ) -> list[Any]:
        """Apply the entries to the owner in memory, then save their rows and, when funds move,
        the spot wallet in one transaction. A failure at any step rebuilds the owner from its
        journal, so memory and disk agree. Returns each entry's result."""
        book = self._books.get(owner)
        rows: list[JournalRow] = []
        if book is None:
            if terms is None:
                raise shape_error("margin", "the margin account is not open")
            book = self._new_book(owner, terms, 1)
            rows.append((1, KIND_OPEN, _encode_json(asdict(terms))))
        seq = book.seq
        results: list[Any] = []
        delta: dict[str, Decimal] = {}
        ledger = LEDGER_TRANSFER
        try:
            for entry in entries:
                result = self._run(book, entry.kind, entry.body)
                if entry.kind == KIND_COMMAND:
                    delta = _spot_delta(_command_of(entry.body), result)
                    ledger = LEDGER_LIQUIDATION if result is not None else LEDGER_TRANSFER
                seq += 1
                rows.append((seq, entry.kind, _encode_json(entry.body)))
                results.append(result)
            self._persist(owner, rows, delta, ledger)
        except Exception:
            self._reload(owner)
            raise
        book.seq = seq
        self._books[owner] = book
        return results

    def _run(self, book: _Book, kind: str, body: Mapping[str, Any]) -> Any:
        if kind == KIND_COMMAND:
            return self._apply_command(book, _command_of(body))
        return self._apply_order(book, str(body["op"]), body["args"])

    def _new_book(self, owner: str, terms: MarginTerms, seq: int) -> _Book:
        wallet = Wallet()
        orders = None
        if self._symbols is not None:
            orders = Account(wallet, self._symbols, self._fees, owner_id=owner)
        return _Book(MarginAccount(terms), seq, wallet, orders)

    def _replay(self, owner: str) -> _Book | None:
        book: _Book | None = None
        for seq, kind, payload in self._journal.load(owner):
            if kind == KIND_OPEN:
                book = self._new_book(owner, _terms_from(payload), seq)
                continue
            if book is None:
                continue
            body: dict[str, Any] = decode(json.loads(payload))
            self._run(book, kind, body)
            book.seq = seq
        return book

    def _reload(self, owner: str) -> None:
        book = self._replay(owner)
        if book is None:
            self._books.pop(owner, None)
        else:
            self._books[owner] = book

    def _apply_command(self, book: _Book, cmd: MarginCommand) -> Liquidation | None:
        acc = _cash(book.account, book.wallet)
        outcome = apply_command(acc, cmd)
        if outcome.liquidation is not None:
            self._sell_all(book, cmd.now)
        else:
            _move(book.wallet, cmd)
        book.account = _cash(outcome.account, book.wallet)
        return outcome.liquidation

    def _sell_all(self, book: _Book, now: int) -> None:
        """A liquidation: the live orders are canceled (their locks come back), then every asset
        in the wallet is sold, so the wallet keeps nothing. The USDT returned goes to spot."""
        if book.orders is not None:
            book.orders.cancel_all(None, now)
            book.orders.drain_events()
        for bal in book.wallet.balances():
            if bal.free > _ZERO:
                book.wallet.debit_free(bal.asset, bal.free)

    def _apply_order(self, book: _Book, op: str, args: Mapping[str, Any]) -> Any:
        orders = book.orders
        if orders is None:
            raise margin_error(
                MarginErrorCode.LIVE_UNAVAILABLE,
                "Live margin orders are not available: no symbols are loaded.",
                "start the app with its market data",
                "symbol",
            )
        if op == "place":
            result: Any = self._place(book, args)
        elif op == "cancel":
            result = orders.cancel(int(args["order_id"]), int(args["now"]))
        elif op == "fill":
            result = orders.apply_fill(
                int(args["order_id"]),
                args["price"],
                args["qty"],
                bool(args["is_maker"]),
                int(args["now"]),
            )
        elif op == "expire":
            result = orders.expire(int(args["order_id"]), int(args["now"]))
        elif op == "trigger":
            order_id = int(args["order_id"])
            orders.mark_triggered(order_id, int(args["now"]))
            book.triggered.add(order_id)
            result = None
        elif op == "trails":
            book.trails = _decode_trails(args["trails"])
            result = None
        else:
            raise shape_error("op", f"unknown order step {op}")
        book.account = _cash(book.account, book.wallet)
        return result

    def _place(self, book: _Book, args: Mapping[str, Any]) -> Order:
        """A live order. Its lock comes from the wallet; a shortfall is borrowed first, within the
        most the account can borrow, else the order is refused with insufficient_balance."""
        req: OrderRequest = args["request"]
        ref: Decimal = args["ref_price"]
        now = int(args["now"])
        prices: dict[str, Decimal] = args["prices"]
        assert book.orders is not None
        info = self._symbols[req.symbol] if self._symbols and req.symbol in self._symbols else None
        if info is None:
            raise shape_error("symbol", f"{req.symbol} is not a symbol of the exchange")
        asset, need = lock_for(req, info, ref)
        free = book.wallet.balance(asset).free
        if free < need:
            self._borrow_to_cover(book, asset, need, free, now, prices)
        return book.orders.place(req, ref, now)

    def _borrow_to_cover(
        self,
        book: _Book,
        asset: str,
        need: Decimal,
        free: Decimal,
        now: int,
        prices: dict[str, Decimal],
    ) -> None:
        short = need - free
        room = book.account.max_borrow(asset, prices)
        if room is None or short > room:
            available = free + (room or _ZERO)
            raise insufficient_balance_error(asset, need, available)
        outcome = apply_command(book.account, MarginCommand(KIND_BORROW, now, asset, short, prices))
        if outcome.liquidation is not None:
            raise insufficient_balance_error(asset, need, free)
        book.wallet.credit(asset, short)
        book.account = _cash(outcome.account, book.wallet)

    # --- helpers ---------------------------------------------------------------------------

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

    def _prices(self, acc: MarginAccount, *extra: str) -> dict[str, Decimal]:
        out: dict[str, Decimal] = {}
        for held in {*acc.collateral, *acc.loans, *extra}:
            if held and held != QUOTE:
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
