"""F25 live futures (B1, B2): one USDⓈ-M futures account per owner (manual, live run, bot or
agent session), rebuilt from its journal.

Each command is one journal row, written with its feed events in one transaction. A failed write
reloads the owner from the journal, so memory and disk agree. Before a command at time `now`, the
funding times up to `now` are charged to the accounts holding that symbol, so funding and trades
keep the order of time. The cursor (the last funding time charged) is in the journal, so a
funding time is charged once, also when it passed while the app was down."""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from papertrading.domain.exchange.book_matcher import TrailState
from papertrading.domain.exchange.funding_clock import funding_times_between
from papertrading.domain.exchange.futures import MarginMode, PositionMode, PositionSide
from papertrading.domain.exchange.futures_account import FuturesAccount, Liquidation
from papertrading.domain.exchange.journal_codec import decode, encode
from papertrading.domain.live.events import SYSTEM_SOURCE, EventKind, FeedDraft, draft
from papertrading.domain.models import Fill, Order, OrderRequest

MARGIN_CALL_RATIO = Decimal("0.8")
_ZERO = Decimal("0")

# The (rate, mark) in effect for a funding time, or None when it is not known yet.
FundingSource = Callable[[str, int], tuple[Decimal, Decimal] | None]
JournalRow = tuple[int, str, str]


class FuturesJournal(Protocol):
    def owners(self) -> list[str]: ...

    def load(self, owner: str) -> list[JournalRow]: ...

    def commit(
        self, batches: Sequence[tuple[str, Sequence[JournalRow]]], drafts: Sequence[FeedDraft]
    ) -> None: ...


@dataclass(slots=True)
class _Entry:
    kind: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FundingCharge:
    """One funding time that moved cash: the account's net flow (negative when it paid)."""

    time: int
    symbol: str
    rate: Decimal
    mark: Decimal
    amount: Decimal


@dataclass(slots=True)
class _State:
    account: FuturesAccount
    seq: int = 0
    deposits: Decimal = _ZERO
    cursors: dict[str, int] = field(default_factory=dict)  # symbol -> last funding time charged
    margin_active: set[str] = field(default_factory=set)
    trails: dict[int, TrailState] = field(default_factory=dict)  # open stops' peaks
    fundings: list[FundingCharge] = field(default_factory=list)  # rebuilt by replay


@dataclass(slots=True)
class _Batch:
    owner: str
    state: _State
    entries: list[_Entry] = field(default_factory=list)


class LiveFutures:
    def __init__(self, journal: FuturesJournal, new_account: Callable[[], FuturesAccount]) -> None:
        self._journal = journal
        self._new_account = new_account
        self._owners: dict[str, _State] = {}
        self._rates: dict[str, Decimal] = {}
        self._marks: dict[str, Decimal] = {}
        for owner in journal.owners():
            self._owners[owner] = self._replay(owner)

    # --- reads -----------------------------------------------------------------------------

    def account(self, owner: str) -> FuturesAccount:
        return self._state(owner).account

    def deposits(self, owner: str) -> Decimal:
        return self._state(owner).deposits

    def owners(self) -> list[str]:
        return sorted(self._owners)

    def trails(self, owner: str) -> dict[int, TrailState]:
        """The trailing peaks of the owner's open stops, as the journal has them."""
        return dict(self._state(owner).trails)

    def mark(self, symbol: str) -> Decimal | None:
        """The last mark price seen on the mark stream for `symbol` since this start."""
        return self._marks.get(symbol)

    def cursors(self, owner: str) -> dict[str, int]:
        """The last funding time charged per symbol, for the owner's symbols."""
        return dict(self._state(owner).cursors)

    def rate(self, symbol: str) -> Decimal | None:
        """The funding rate of the last mark update of `symbol` since this start."""
        return self._rates.get(symbol)

    def fundings(self, owner: str) -> list[FundingCharge]:
        """The owner's funding charges that moved cash, oldest first."""
        return list(self._state(owner).fundings)

    # --- commands --------------------------------------------------------------------------

    def deposit(self, owner: str, amount: Decimal, now: int) -> None:
        self._execute(owner, _Entry("deposit", {"amount": amount, "now": now}))

    def set_leverage(self, owner: str, symbol: str, leverage: int, now: int) -> None:
        args = {"symbol": symbol, "leverage": leverage, "now": now}
        self._execute(owner, _Entry("set_leverage", args))

    def set_margin_mode(self, owner: str, symbol: str, mode: MarginMode, now: int) -> None:
        args = {"symbol": symbol, "mode": mode, "now": now}
        self._execute(owner, _Entry("set_margin_mode", args))

    def set_position_mode(self, owner: str, mode: PositionMode, now: int) -> None:
        self._execute(owner, _Entry("set_position_mode", {"mode": mode, "now": now}))

    def place(self, owner: str, request: OrderRequest, ref_price: Decimal, now: int) -> Order:
        args = {"request": request, "ref_price": ref_price, "now": now}
        result: Order = self._execute(owner, _Entry("place", args))
        return result

    def cancel(self, owner: str, order_id: int, now: int) -> Order:
        result: Order = self._execute(owner, _Entry("cancel", {"order_id": order_id, "now": now}))
        return result

    def fill(
        self, owner: str, order_id: int, price: Decimal, qty: Decimal, is_maker: bool, now: int
    ) -> Fill:
        args = {"order_id": order_id, "price": price, "qty": qty, "is_maker": is_maker, "now": now}
        result: Fill = self._execute(owner, _Entry("fill", args))
        return result

    def expire(self, owner: str, order_id: int, now: int) -> Order:
        result: Order = self._execute(owner, _Entry("expire", {"order_id": order_id, "now": now}))
        return result

    def trigger(self, owner: str, order_id: int, now: int) -> None:
        self._execute(owner, _Entry("trigger", {"order_id": order_id, "now": now}))

    def set_position_stops(
        self,
        owner: str,
        symbol: str,
        position_side: PositionSide,
        take_profit: Decimal | None,
        stop_loss: Decimal | None,
        now: int,
    ) -> list[Order]:
        args = {
            "symbol": symbol,
            "side": position_side,
            "take_profit": take_profit,
            "stop_loss": stop_loss,
            "now": now,
        }
        result: list[Order] = self._execute(owner, _Entry("position_stops", args))
        return result

    def set_trigger_price_type(self, owner: str, symbol: str, trigger: str, now: int) -> None:
        args = {"symbol": symbol, "trigger": trigger, "now": now}
        self._execute(owner, _Entry("set_trigger", args))

    def set_trails(self, owner: str, trails: Mapping[int, TrailState], now: int) -> None:
        """Journal the trailing peaks that moved, so a restart resumes them."""
        self._execute(owner, _Entry("trails", {"trails": _encode_trails(trails), "now": now}))

    def withdraw(self, owner: str, amount: Decimal, now: int) -> None:
        """Take free quote cash out of the owner's account (a live run's release to its wallet)."""
        self._execute(owner, _Entry("withdraw", {"amount": amount, "now": now}))

    def recover(self, now: int, source: FundingSource) -> list[FeedDraft]:
        """At start: charge the funding times that passed while the app was down, from the
        historical rates and marks `source` gives."""
        batches: list[_Batch] = []
        drafts: list[FeedDraft] = []
        for owner, state in self._owners.items():
            batch = _Batch(owner, state)
            for symbol in list(state.cursors):
                for entry in self._funding_entries(state, symbol, now, source):
                    drafts += self._run_funding(batch, entry)
            if batch.entries:
                batches.append(batch)
        self._persist(batches, drafts)
        return drafts

    def on_mark(self, symbol: str, mark: Decimal, rate: Decimal, now: int) -> list[FeedDraft]:
        """A mark price update: charge due funding, close the legs the mark reaches, and raise
        margin calls. The rate and mark of the previous update are the ones in effect before a
        funding time that passed since then."""
        batches: list[_Batch] = []
        drafts: list[FeedDraft] = []
        for owner, state in self._owners.items():
            batch = _Batch(owner, state)
            state.account.record_mark(symbol, mark)
            if symbol in state.cursors:
                for entry in self._funding_entries(state, symbol, now, self._memory):
                    drafts += self._run_funding(batch, entry)
            liquidations = self._liquidate(batch, now)
            drafts += self._liquidation_drafts(owner, liquidations)
            drafts += self._margin_drafts(owner, state, now)
            if batch.entries:
                batches.append(batch)
        self._rates[symbol] = rate
        self._marks[symbol] = mark
        self._persist(batches, drafts)
        return drafts

    # --- internals -------------------------------------------------------------------------

    def _state(self, owner: str) -> _State:
        state = self._owners.get(owner)
        if state is None:
            state = _State(self._new_account())
            self._owners[owner] = state
        return state

    def _memory(self, symbol: str, _time: int) -> tuple[Decimal, Decimal] | None:
        if symbol in self._rates and symbol in self._marks:
            return self._rates[symbol], self._marks[symbol]
        return None

    def _execute(self, owner: str, entry: _Entry) -> Any:
        state = self._state(owner)
        batch = _Batch(owner, state)
        now = int(entry.args["now"])
        result: Any = None
        drafts: list[FeedDraft] = []
        try:
            for symbol in list(state.cursors):
                for funding in self._funding_entries(state, symbol, now, self._memory):
                    drafts += self._run_funding(batch, funding)
            result = self._run(batch, entry)
            self._persist([batch], drafts)
        except Exception:
            self._owners[owner] = self._replay(owner)
            raise
        return result

    def _run(self, batch: _Batch, entry: _Entry) -> Any:
        batch.entries.append(entry)
        return _apply(batch.state, entry.kind, entry.args)

    def _run_funding(self, batch: _Batch, entry: _Entry) -> list[FeedDraft]:
        flows: list[Decimal] = self._run(batch, entry)
        total = sum(flows, _ZERO)
        if total == _ZERO:
            return []
        symbol = str(entry.args["symbol"])
        rate = entry.args["rate"]
        message = f"Funding of {total} {symbol} charged to {batch.owner} (rate {rate})"
        data = {"owner": batch.owner, "symbol": symbol, "amount": str(total)}
        return [draft(EventKind.FUNDING, int(entry.args["time"]), SYSTEM_SOURCE, message, data)]

    def _funding_entries(
        self, state: _State, symbol: str, now: int, source: FundingSource
    ) -> list[_Entry]:
        entries: list[_Entry] = []
        for time in funding_times_between(state.cursors[symbol], now):
            point = source(symbol, time)
            if point is None:
                break
            rate, mark = point
            args = {"symbol": symbol, "time": time, "rate": rate, "mark": mark}
            entries.append(_Entry("funding", args))
        return entries

    def _liquidate(self, batch: _Batch, now: int) -> list[Liquidation]:
        """Check every symbol the account holds at its latest mark: a cross leg's liquidation
        price moves with the other symbols' marks, so a tick on one symbol can close another."""
        account = batch.state.account
        marks = account.marks()
        events: list[Liquidation] = []
        for symbol in account.held_symbols():
            mark = marks.get(symbol)
            if mark is None or not account.liquidation_candidates(symbol, mark, mark):
                continue
            args = {"symbol": symbol, "high": mark, "low": mark, "now": now, "marks": marks}
            events += self._run(batch, _Entry("liquidate", args))
        return events

    def _liquidation_drafts(self, owner: str, events: list[Liquidation]) -> list[FeedDraft]:
        drafts: list[FeedDraft] = []
        for event in events:
            message = (
                f"Liquidated {owner} {event.symbol} {event.side} at {event.price}; "
                f"realised {event.realised}, clearance fee {event.clearance_fee}"
            )
            data = {"owner": owner, "symbol": event.symbol, "side": str(event.side)}
            data |= {"price": str(event.price), "realised": str(event.realised)}
            drafts.append(draft(EventKind.LIQUIDATION, event.time, SYSTEM_SOURCE, message, data))
        return drafts

    def _margin_drafts(self, owner: str, state: _State, now: int) -> list[FeedDraft]:
        """Margin calls per held symbol; a cross ratio is the account's, so it moves with others."""
        drafts: list[FeedDraft] = []
        marks = state.account.marks()
        for symbol in state.account.held_symbols():
            mark = marks.get(symbol)
            if mark is None:
                continue
            drafts += self._margin_draft(owner, state, symbol, mark, now)
        return drafts

    def _margin_draft(
        self, owner: str, state: _State, symbol: str, mark: Decimal, now: int
    ) -> list[FeedDraft]:
        views = state.account.views(symbol, mark)
        ratio = max((view.margin_ratio for view in views), default=_ZERO)
        if ratio < MARGIN_CALL_RATIO:
            state.margin_active.discard(symbol)
            return []
        if symbol in state.margin_active:
            return []
        state.margin_active.add(symbol)
        message = f"Margin call for {owner} on {symbol}: margin ratio {ratio}"
        data = {"owner": owner, "symbol": symbol, "margin_ratio": str(ratio)}
        return [draft(EventKind.MARGIN_CALL, now, SYSTEM_SOURCE, message, data)]

    def _persist(self, batches: Sequence[_Batch], drafts: Sequence[FeedDraft]) -> None:
        if not batches and not drafts:
            return
        rows: list[tuple[str, Sequence[JournalRow]]] = []
        for batch in batches:
            journal_rows: list[JournalRow] = []
            for entry in batch.entries:
                batch.state.seq += 1
                payload = json.dumps({"kind": entry.kind, "args": encode(entry.args)})
                journal_rows.append((batch.state.seq, entry.kind, payload))
            rows.append((batch.owner, journal_rows))
        self._journal.commit(rows, drafts)

    def _replay(self, owner: str) -> _State:
        state = _State(self._new_account())
        for seq, kind, payload in self._journal.load(owner):
            args = decode(json.loads(payload)["args"])
            _apply(state, kind, args)
            state.seq = seq
        return state


def _encode_trails(trails: Mapping[int, TrailState]) -> dict[str, dict[str, Any]]:
    return {
        str(order_id): {"active": t.active, "extreme": t.extreme, "ref": t.ref}
        for order_id, t in trails.items()
    }


def _decode_trails(raw: Mapping[str, Mapping[str, Any]]) -> dict[int, TrailState]:
    return {
        int(order_id): TrailState(bool(t["active"]), Decimal(t["extreme"]), Decimal(t["ref"]))
        for order_id, t in raw.items()
    }


def _apply(state: _State, kind: str, args: Mapping[str, Any]) -> Any:
    account = state.account
    if kind == "deposit":
        amount: Decimal = args["amount"]
        account.wallet.credit(account.quote_asset, amount)
        state.deposits += amount
        return None
    if kind == "withdraw":
        amount = args["amount"]
        account.wallet.debit_free(account.quote_asset, amount)
        state.deposits -= amount
        return None
    if kind == "expire":
        return account.expire(int(args["order_id"]), int(args["now"]))
    if kind == "trigger":
        account.mark_triggered(int(args["order_id"]), int(args["now"]))
        return None
    if kind == "funding":
        symbol = str(args["symbol"])
        time = int(args["time"])
        state.cursors[symbol] = time
        flows = account.apply_funding_by_leg(symbol, args["rate"], args["mark"], time)
        total = sum(flows, _ZERO)
        if total != _ZERO:
            charge = FundingCharge(time, symbol, args["rate"], args["mark"], total)
            state.fundings.append(charge)
        return flows
    if kind == "liquidate":
        # The marks the check saw are journaled with it, so a replay values the cross legs alike.
        for name, mark in dict(args.get("marks", {})).items():
            account.record_mark(str(name), mark)
        return account.check_liquidation(args["symbol"], args["high"], args["low"], args["now"])
    if kind == "place":
        request: OrderRequest = args["request"]
        state.cursors.setdefault(request.symbol, int(args["now"]))
        return account.place(request, args["ref_price"], int(args["now"]))
    if kind == "set_leverage":
        state.cursors.setdefault(str(args["symbol"]), int(args["now"]))
        account.set_leverage(str(args["symbol"]), int(args["leverage"]))
        return None
    if kind == "set_margin_mode":
        state.cursors.setdefault(str(args["symbol"]), int(args["now"]))
        account.set_margin_mode(str(args["symbol"]), args["mode"])
        return None
    if kind == "set_trigger":
        account.set_trigger_price_type(str(args["symbol"]), str(args["trigger"]))
        return None
    if kind == "trails":
        state.trails = _decode_trails(args["trails"])
        return None
    if kind == "position_stops":
        return account.set_position_stops(
            str(args["symbol"]),
            PositionSide(args["side"]),
            args["take_profit"],
            args["stop_loss"],
            int(args["now"]),
        )
    if kind == "set_position_mode":
        account.set_position_mode(args["mode"])
        return None
    if kind == "cancel":
        return account.cancel(int(args["order_id"]), int(args["now"]))
    if kind == "fill":
        return account.apply_fill(
            int(args["order_id"]),
            args["price"],
            args["qty"],
            bool(args["is_maker"]),
            int(args["now"]),
        )
    raise ValueError(f"unknown journal command {kind}")
