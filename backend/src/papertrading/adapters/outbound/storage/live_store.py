"""SqliteLiveStore: live runs in SQLite (F16, migration 5).

A run's configuration and scalar state are JSON rows. Its orders and fills are one row each,
written only when they change, so a candle's save is a few small inserts. Decimals are TEXT.
Every `create` and `commit` is one transaction: all of it or nothing.
"""

import json
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import replace
from decimal import Decimal
from typing import Any

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import insert_feed
from papertrading.adapters.outbound.storage.trading_store import (
    _ORDER_COLUMNS,
    _order_row,
    fill_from,
    order_from,
)
from papertrading.application.ports import (
    AccountEventRow,
    LedgerRow,
    LiveChange,
    LiveRunConfig,
    LiveRunRecord,
    LiveRunState,
)
from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.errors import ErrorInfo
from papertrading.domain.exchange.account import AccountState
from papertrading.domain.exchange.book_matcher import MatcherState, TrailState
from papertrading.domain.live.risk import RiskStops
from papertrading.domain.models import Fill, Order

LIMIT_KEY = "live_limit"


def _dec(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _stops_json(stops: RiskStops) -> dict[str, str | None]:
    return {
        "stop_loss_pct": _text(stops.stop_loss_pct),
        "take_profit_pct": _text(stops.take_profit_pct),
        "stop_below": _text(stops.stop_below),
        "stop_above": _text(stops.stop_above),
    }


def _stops_from(raw: Mapping[str, Any]) -> RiskStops:
    return RiskStops(
        stop_loss_pct=_dec(raw["stop_loss_pct"]),
        take_profit_pct=_dec(raw["take_profit_pct"]),
        stop_below=_dec(raw["stop_below"]),
        stop_above=_dec(raw["stop_above"]),
    )


def _config_json(config: LiveRunConfig) -> str:
    return json.dumps(
        {
            "run_id": config.run_id,
            "created": config.created,
            "label": config.label,
            "code": config.code,
            "params": dict(config.params),
            "seed": config.seed,
            "symbol": config.symbol,
            "timeframe": config.timeframe,
            "quote_asset": config.quote_asset,
            "base_asset": config.base_asset,
            "start_quote": str(config.start_quote),
            "start_base": str(config.start_base),
            "start_value": str(config.start_value),
            "stops": _stops_json(config.stops),
            "market": config.market,
            "stop_on_liquidation": config.stop_on_liquidation,
        }
    )


def _config_from(raw: Mapping[str, Any]) -> LiveRunConfig:
    return LiveRunConfig(
        run_id=str(raw["run_id"]),
        created=int(raw["created"]),
        label=str(raw["label"]),
        code=str(raw["code"]),
        params=dict(raw["params"]),
        seed=int(raw["seed"]),
        symbol=str(raw["symbol"]),
        timeframe=str(raw["timeframe"]),
        quote_asset=str(raw["quote_asset"]),
        base_asset=str(raw["base_asset"]),
        start_quote=Decimal(raw["start_quote"]),
        start_base=Decimal(raw["start_base"]),
        start_value=Decimal(raw["start_value"]),
        stops=_stops_from(raw["stops"]),
        market=str(raw.get("market", "spot")),
        stop_on_liquidation=bool(raw.get("stop_on_liquidation", False)),
    )


def _error_json(error: ErrorInfo | None) -> dict[str, Any] | None:
    if error is None:
        return None
    return {
        "code": error.code,
        "message": error.message,
        "hint": error.hint,
        "location": error.location,
        "details": dict(error.details),
    }


def _error_from(raw: Mapping[str, Any] | None) -> ErrorInfo | None:
    if raw is None:
        return None
    return ErrorInfo(
        code=str(raw["code"]),
        message=str(raw["message"]),
        hint=raw["hint"],
        location=raw["location"],
        details=dict(raw["details"]),
    )


def state_json(state: LiveRunState) -> str:
    account = state.account
    matcher = state.matcher
    return json.dumps(
        {
            "status": state.status,
            "last_candle": state.last_candle,
            "processed": state.processed,
            "ended": state.ended,
            "stop_reason": state.stop_reason,
            "error": _error_json(state.error),
            "wallet": {a: [str(f), str(lk)] for a, (f, lk) in state.wallet.items()},
            "order_locks": {str(i): [a, str(v)] for i, (a, v) in account.order_locks.items()},
            "list_locks": {str(i): [a, str(v)] for i, (a, v) in account.list_locks.items()},
            "leg_allot": {str(i): str(v) for i, v in account.leg_allot.items()},
            "next_order_id": account.next_order_id,
            "next_trade_id": account.next_trade_id,
            "next_list_id": account.next_list_id,
            "triggered": sorted(matcher.triggered),
            "trails": {
                str(i): [t.active, str(t.extreme), str(t.ref)] for i, t in matcher.trails.items()
            },
            "crossed": {
                str(i): {str(p): str(q) for p, q in levels.items()}
                for i, levels in matcher.crossed.items()
            },
        }
    )


def state_from(raw: Mapping[str, Any], orders: list[Order], fills: list[Fill]) -> LiveRunState:
    account = AccountState(
        orders=orders,
        fills=fills,
        order_locks={int(i): (str(v[0]), Decimal(v[1])) for i, v in raw["order_locks"].items()},
        list_locks={int(i): (str(v[0]), Decimal(v[1])) for i, v in raw["list_locks"].items()},
        leg_allot={int(i): Decimal(v) for i, v in raw["leg_allot"].items()},
        next_order_id=int(raw["next_order_id"]),
        next_trade_id=int(raw["next_trade_id"]),
        next_list_id=int(raw["next_list_id"]),
    )
    matcher = MatcherState(
        triggered=frozenset(int(i) for i in raw["triggered"]),
        trails={
            int(i): TrailState(bool(v[0]), Decimal(v[1]), Decimal(v[2]))
            for i, v in raw["trails"].items()
        },
        crossed={
            int(i): {Decimal(p): Decimal(q) for p, q in levels.items()}
            for i, levels in raw["crossed"].items()
        },
    )
    last = raw["last_candle"]
    ended = raw["ended"]
    return LiveRunState(
        status=str(raw["status"]),
        last_candle=None if last is None else int(last),
        wallet={a: (Decimal(v[0]), Decimal(v[1])) for a, v in raw["wallet"].items()},
        account=account,
        matcher=matcher,
        processed=int(raw["processed"]),
        ended=None if ended is None else int(ended),
        stop_reason=raw["stop_reason"],
        error=_error_from(raw["error"]),
    )


def order_json(order: Order, account: AccountState, triggered: frozenset[int]) -> str:
    row = _order_row(order, account, triggered)
    return json.dumps(dict(zip(_ORDER_COLUMNS, row, strict=True)))


def fill_json(fill: Fill) -> str:
    return json.dumps(
        {
            "trade_id": fill.trade_id,
            "order_id": fill.order_id,
            "symbol": fill.symbol,
            "side": str(fill.side),
            "price": str(fill.price),
            "qty": str(fill.qty),
            "quote_qty": str(fill.quote_qty),
            "commission": str(fill.commission),
            "commission_asset": fill.commission_asset,
            "is_maker": fill.is_maker,
            "time": fill.time,
        }
    )


class SqliteLiveStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, config: LiveRunConfig, change: LiveChange) -> None:
        state = change.state
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO live_runs (run_id, created, status, label, symbol, timeframe, "
                "config, state, parent_agent_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    config.run_id,
                    config.created,
                    state.status,
                    config.label,
                    config.symbol,
                    config.timeframe,
                    _config_json(config),
                    state_json(state),
                    config.parent_agent_id,
                ),
            )
            self._write(conn, change)

    def commit(self, change: LiveChange) -> None:
        state = change.state
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE live_runs SET status = ?, state = ? WHERE run_id = ?",
                (state.status, state_json(state), change.run_id),
            )
            self._write(conn, change)

    def load(self, run_id: str) -> LiveRunRecord | None:
        rows = self._db.query("SELECT * FROM live_runs WHERE run_id = ?", (run_id,))
        return self._record(rows[0]) if rows else None

    def active(self) -> list[LiveRunRecord]:
        rows = self._db.query(
            "SELECT * FROM live_runs WHERE status = 'running' ORDER BY created, run_id"
        )
        return [self._record(r) for r in rows]

    def unit(self) -> AbstractContextManager[Any]:
        return self._db.transaction()

    def starting(self) -> list[LiveRunRecord]:
        rows = self._db.query(
            "SELECT * FROM live_runs WHERE status = 'starting' ORDER BY created, run_id"
        )
        return [self._record(r) for r in rows]

    def runs(self, limit: int) -> list[LiveRunRecord]:
        rows = self._db.query(
            "SELECT * FROM live_runs ORDER BY created DESC, run_id DESC LIMIT ?", (limit,)
        )
        return [self._record(r) for r in rows]

    def equity(self, run_id: str) -> list[EquityPoint]:
        rows = self._db.query(
            "SELECT time, equity FROM live_equity WHERE run_id = ? ORDER BY time", (run_id,)
        )
        return [EquityPoint(int(r["time"]), Decimal(r["equity"])) for r in rows]

    def events(self, run_id: str) -> list[AccountEventRow]:
        rows = self._db.query(
            "SELECT event_id, time, kind, detail FROM live_events WHERE run_id = ? "
            "ORDER BY event_id",
            (run_id,),
        )
        return [
            AccountEventRow(int(r["time"]), str(r["kind"]), str(r["detail"]), int(r["event_id"]))
            for r in rows
        ]

    def of_parent(self, agent_id: str) -> list[LiveRunRecord]:
        rows = self._db.query(
            "SELECT * FROM live_runs WHERE parent_agent_id = ? ORDER BY created, run_id",
            (agent_id,),
        )
        return [self._record(r) for r in rows]

    def starts_since(self, agent_id: str, since: int) -> int:
        rows = self._db.query(
            "SELECT COUNT(*) AS n FROM live_runs WHERE parent_agent_id = ? AND created > ?",
            (agent_id, since),
        )
        return int(rows[0]["n"])

    def get_limit(self) -> int | None:
        rows = self._db.query("SELECT value FROM trading_meta WHERE key = ?", (LIMIT_KEY,))
        return int(rows[0]["value"]) if rows else None

    def set_limit(self, value: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO trading_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (LIMIT_KEY, str(value)),
            )

    def _record(self, row: Any) -> LiveRunRecord:
        run_id = str(row["run_id"])
        orders = [
            order_from(json.loads(r["body"]))
            for r in self._db.query(
                "SELECT body FROM live_orders WHERE run_id = ? ORDER BY order_id", (run_id,)
            )
        ]
        fills = [
            fill_from(json.loads(r["body"]))
            for r in self._db.query(
                "SELECT body FROM live_fills WHERE run_id = ? ORDER BY trade_id", (run_id,)
            )
        ]
        config = replace(
            _config_from(json.loads(row["config"])), parent_agent_id=row["parent_agent_id"]
        )
        state = state_from(json.loads(row["state"]), orders, fills)
        return LiveRunRecord(config, state)

    def _write(self, conn: Any, change: LiveChange) -> None:
        run_id = change.run_id
        account = change.state.account
        triggered = change.state.matcher.triggered
        conn.executemany(
            "INSERT INTO live_orders (run_id, order_id, body) VALUES (?, ?, ?) "
            "ON CONFLICT (run_id, order_id) DO UPDATE SET body = excluded.body",
            [(run_id, o.order_id, order_json(o, account, triggered)) for o in change.orders],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO live_fills (run_id, trade_id, body) VALUES (?, ?, ?)",
            [(run_id, f.trade_id, fill_json(f)) for f in change.fills],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO live_equity (run_id, time, equity) VALUES (?, ?, ?)",
            [(run_id, p.time, str(p.equity)) for p in change.equity],
        )
        conn.executemany(
            "INSERT INTO live_events (run_id, time, kind, detail) VALUES (?, ?, ?, ?)",
            [(run_id, e.time, e.kind, e.detail) for e in change.events],
        )
        conn.executemany(
            "INSERT INTO ledger (time, wallet, kind, asset, free_delta, locked_delta, "
            "order_id, trade_id, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [_ledger_values(row) for row in change.ledger],
        )
        insert_feed(conn, change.feed)


def _ledger_values(row: LedgerRow) -> tuple[Any, ...]:
    return (
        row.time,
        row.wallet,
        row.kind,
        row.asset,
        str(row.free_delta),
        str(row.locked_delta),
        row.order_id,
        row.trade_id,
        row.note,
    )
