"""SqliteTradingStore: the paper account (balances, orders, fills, ledger, events) in SQLite.

Decimals are stored as TEXT. `commit` writes the whole change in one transaction, so a failed
write leaves the database as it was before the change.
"""

from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import insert_feed
from papertrading.application.ports import (
    AccountEventRow,
    BalanceRow,
    LedgerRow,
    TradingChange,
    TradingState,
)
from papertrading.domain.exchange.account import AccountState
from papertrading.domain.exchange.book_matcher import MatcherState, TrailState
from papertrading.domain.models import (
    Fill,
    Order,
    OrderSource,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)

_ORDER_COLUMNS = (
    "order_id",
    "client_order_id",
    "symbol",
    "side",
    "type",
    "time_in_force",
    "orig_qty",
    "orig_quote_order_qty",
    "price",
    "stop_price",
    "trailing_delta",
    "status",
    "executed_qty",
    "cummulative_quote_qty",
    "time",
    "update_time",
    "source",
    "source_id",
    "order_list_id",
    "lock_asset",
    "lock_amount",
    "leg_allot",
    "triggered",
)


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _order_row(order: Order, state: AccountState, triggered: frozenset[int]) -> tuple[Any, ...]:
    lock = state.order_locks.get(order.order_id)
    leg = state.leg_allot.get(order.order_id)
    return (
        order.order_id,
        order.client_order_id,
        order.symbol,
        str(order.side),
        str(order.type),
        None if order.time_in_force is None else str(order.time_in_force),
        str(order.orig_qty),
        _text(order.orig_quote_order_qty),
        _text(order.price),
        _text(order.stop_price),
        order.trailing_delta,
        str(order.status),
        str(order.executed_qty),
        str(order.cummulative_quote_qty),
        order.time,
        order.update_time,
        str(order.source),
        order.source_id,
        order.order_list_id,
        None if lock is None else lock[0],
        None if lock is None else str(lock[1]),
        _text(leg),
        1 if order.order_id in triggered else 0,
    )


def _order_from(row: Any) -> Order:
    return Order(
        order_id=int(row["order_id"]),
        client_order_id=str(row["client_order_id"]),
        symbol=str(row["symbol"]),
        side=Side(row["side"]),
        type=OrderType(row["type"]),
        time_in_force=None if row["time_in_force"] is None else TimeInForce(row["time_in_force"]),
        orig_qty=Decimal(row["orig_qty"]),
        orig_quote_order_qty=_dec(row["orig_quote_order_qty"]),
        price=_dec(row["price"]),
        stop_price=_dec(row["stop_price"]),
        trailing_delta=None if row["trailing_delta"] is None else int(row["trailing_delta"]),
        status=OrderStatus(row["status"]),
        executed_qty=Decimal(row["executed_qty"]),
        cummulative_quote_qty=Decimal(row["cummulative_quote_qty"]),
        time=int(row["time"]),
        update_time=int(row["update_time"]),
        source=OrderSource(row["source"]),
        source_id=row["source_id"],
        order_list_id=int(row["order_list_id"]),
    )


def _fill_from(row: Any) -> Fill:
    return Fill(
        trade_id=int(row["trade_id"]),
        order_id=int(row["order_id"]),
        symbol=str(row["symbol"]),
        side=Side(row["side"]),
        price=Decimal(row["price"]),
        qty=Decimal(row["qty"]),
        quote_qty=Decimal(row["quote_qty"]),
        commission=Decimal(row["commission"]),
        commission_asset=str(row["commission_asset"]),
        is_maker=bool(row["is_maker"]),
        time=int(row["time"]),
    )


def _ledger_from(row: Any) -> LedgerRow:
    return LedgerRow(
        time=int(row["time"]),
        wallet=str(row["wallet"]),
        kind=str(row["kind"]),
        asset=str(row["asset"]),
        free_delta=Decimal(row["free_delta"]),
        locked_delta=Decimal(row["locked_delta"]),
        order_id=None if row["order_id"] is None else int(row["order_id"]),
        trade_id=None if row["trade_id"] is None else int(row["trade_id"]),
        note=row["note"],
        entry_id=int(row["entry_id"]),
    )


def _next_id(values: Iterable[int]) -> int:
    return max(values, default=0) + 1


class SqliteTradingStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def load(self) -> TradingState:
        meta = {
            str(r["key"]): str(r["value"]) for r in self._db.query("SELECT * FROM trading_meta")
        }
        balances = [
            BalanceRow(str(r["wallet"]), str(r["asset"]), Decimal(r["free"]), Decimal(r["locked"]))
            for r in self._db.query("SELECT * FROM wallet_balances ORDER BY wallet, asset")
        ]
        order_rows = self._db.query("SELECT * FROM paper_orders ORDER BY order_id")
        orders = [_order_from(r) for r in order_rows]
        order_locks = {
            int(r["order_id"]): (str(r["lock_asset"]), Decimal(r["lock_amount"]))
            for r in order_rows
            if r["lock_asset"] is not None
        }
        leg_allot = {
            int(r["order_id"]): Decimal(r["leg_allot"])
            for r in order_rows
            if r["leg_allot"] is not None
        }
        list_locks = {
            int(r["list_id"]): (str(r["asset"]), Decimal(r["amount"]))
            for r in self._db.query("SELECT * FROM paper_order_lists")
        }
        fills = [
            _fill_from(r) for r in self._db.query("SELECT * FROM paper_fills ORDER BY trade_id")
        ]
        triggered = frozenset(int(r["order_id"]) for r in order_rows if r["triggered"])
        trails = {
            int(r["order_id"]): TrailState(
                bool(r["active"]), Decimal(r["extreme"]), Decimal(r["ref"])
            )
            for r in self._db.query("SELECT * FROM paper_trails")
        }
        crossed: dict[int, dict[Decimal, Decimal]] = {}
        for r in self._db.query("SELECT * FROM paper_crossed"):
            crossed.setdefault(int(r["order_id"]), {})[Decimal(r["price"])] = Decimal(r["qty"])
        account = AccountState(
            orders=orders,
            fills=fills,
            order_locks=order_locks,
            list_locks=list_locks,
            leg_allot=leg_allot,
            next_order_id=_next_id(o.order_id for o in orders),
            next_trade_id=_next_id(f.trade_id for f in fills),
            next_list_id=_next_id(list_locks),
        )
        last = meta.get("last_seen")
        return TradingState(
            initialized=meta.get("initialized") == "1",
            balances=balances,
            account=account,
            matcher=MatcherState(triggered=triggered, trails=trails, crossed=crossed),
            last_seen=None if last is None else int(last),
        )

    def commit(self, change: TradingChange) -> None:
        state = change.account
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM wallet_balances")
            conn.executemany(
                "INSERT INTO wallet_balances (wallet, asset, free, locked) VALUES (?, ?, ?, ?)",
                [(b.wallet, b.asset, str(b.free), str(b.locked)) for b in change.balances],
            )
            conn.execute("DELETE FROM paper_order_lists")
            conn.executemany(
                "INSERT INTO paper_order_lists (list_id, asset, amount) VALUES (?, ?, ?)",
                [(lid, asset, str(amount)) for lid, (asset, amount) in state.list_locks.items()],
            )
            placeholders = ", ".join("?" for _ in _ORDER_COLUMNS)
            updates = ", ".join(f"{c} = excluded.{c}" for c in _ORDER_COLUMNS if c != "order_id")
            conn.executemany(
                f"INSERT INTO paper_orders ({', '.join(_ORDER_COLUMNS)}) VALUES ({placeholders}) "
                f"ON CONFLICT (order_id) DO UPDATE SET {updates}",
                [_order_row(o, state, change.matcher.triggered) for o in state.orders],
            )
            conn.execute("DELETE FROM paper_trails")
            conn.executemany(
                "INSERT INTO paper_trails (order_id, active, extreme, ref) VALUES (?, ?, ?, ?)",
                [
                    (oid, 1 if t.active else 0, str(t.extreme), str(t.ref))
                    for oid, t in change.matcher.trails.items()
                ],
            )
            conn.execute("DELETE FROM paper_crossed")
            conn.executemany(
                "INSERT INTO paper_crossed (order_id, price, qty) VALUES (?, ?, ?)",
                [
                    (oid, str(price), str(qty))
                    for oid, levels in change.matcher.crossed.items()
                    for price, qty in levels.items()
                ],
            )
            conn.executemany(
                "INSERT OR IGNORE INTO paper_fills (trade_id, order_id, symbol, side, price, qty, "
                "quote_qty, commission, commission_asset, is_maker, time) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        f.trade_id,
                        f.order_id,
                        f.symbol,
                        str(f.side),
                        str(f.price),
                        str(f.qty),
                        str(f.quote_qty),
                        str(f.commission),
                        f.commission_asset,
                        1 if f.is_maker else 0,
                        f.time,
                    )
                    for f in state.fills
                ],
            )
            conn.executemany(
                "INSERT INTO ledger (time, wallet, kind, asset, free_delta, locked_delta, "
                "order_id, trade_id, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        e.time,
                        e.wallet,
                        e.kind,
                        e.asset,
                        str(e.free_delta),
                        str(e.locked_delta),
                        e.order_id,
                        e.trade_id,
                        e.note,
                    )
                    for e in change.ledger
                ],
            )
            conn.executemany(
                "INSERT INTO account_events (time, kind, detail) VALUES (?, ?, ?)",
                [(e.time, e.kind, e.detail) for e in change.events],
            )
            insert_feed(conn, change.feed)
            if change.initialized:
                conn.execute(
                    "INSERT INTO trading_meta (key, value) VALUES ('initialized', '1') "
                    "ON CONFLICT (key) DO UPDATE SET value = excluded.value"
                )
            conn.execute(
                "INSERT INTO trading_meta (key, value) VALUES ('last_seen', ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (str(change.last_seen),),
            )

    def has_open_orders(self) -> bool:
        rows = self._db.query(
            "SELECT COUNT(*) AS n FROM paper_orders WHERE status IN (?, ?)",
            (str(OrderStatus.NEW), str(OrderStatus.PARTIALLY_FILLED)),
        )
        return int(rows[0]["n"]) > 0

    def ledger(self, wallet: str | None, limit: int, offset: int) -> list[LedgerRow]:
        if wallet is None:
            rows = self._db.query(
                "SELECT * FROM ledger ORDER BY entry_id DESC LIMIT ? OFFSET ?", (limit, offset)
            )
        else:
            rows = self._db.query(
                "SELECT * FROM ledger WHERE wallet = ? ORDER BY entry_id DESC LIMIT ? OFFSET ?",
                (wallet, limit, offset),
            )
        return [_ledger_from(r) for r in rows]

    def events(self) -> list[AccountEventRow]:
        return [
            AccountEventRow(int(r["time"]), str(r["kind"]), str(r["detail"]), int(r["event_id"]))
            for r in self._db.query("SELECT * FROM account_events ORDER BY event_id")
        ]
