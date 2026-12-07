"""SqliteFeedStore: the event feed, price alerts, the notify rule and the webhook URL (F17).

`insert_feed` is called from the other stores' commits, so a feed event is written in the same
transaction as the change it describes. Everything else here opens its own transaction or joins
an open one through `Database.transaction`.
"""

import json
from collections.abc import Sequence
from contextlib import AbstractContextManager
from decimal import Decimal
from typing import Any

from papertrading.adapters.outbound.storage.database import Database
from papertrading.application.ports import FeedEvent
from papertrading.domain.live.events import (
    SEVERITY_RANK,
    AlertCondition,
    AlertMode,
    FeedDraft,
    NotifyRule,
    PriceAlert,
    Severity,
)

RULE_KEY = "notify_rule"
WEBHOOK_KEY = "webhook_url"
CURSOR_KEY = "webhook_cursor"


def insert_feed(conn: Any, drafts: Sequence[FeedDraft]) -> None:
    """Write the drafts inside the transaction `conn` belongs to."""
    if not drafts:
        return
    conn.executemany(
        "INSERT INTO events (time, kind, severity, source, message, data) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (d.time, d.kind, d.severity, d.source, d.message, json.dumps(dict(d.data)))
            for d in drafts
        ],
    )


def _event(row: Any) -> FeedEvent:
    return FeedEvent(
        id=int(row["id"]),
        time=int(row["time"]),
        kind=str(row["kind"]),
        severity=str(row["severity"]),
        source=str(row["source"]),
        message=str(row["message"]),
        data=dict(json.loads(row["data"])),
    )


def _alert(row: Any) -> PriceAlert:
    return PriceAlert(
        alert_id=str(row["alert_id"]),
        symbol=str(row["symbol"]),
        condition=AlertCondition(row["condition"]),
        value=Decimal(row["value"]),
        mode=AlertMode(row["mode"]),
        cooldown_ms=int(row["cooldown_ms"]),
        created=int(row["created"]),
        last_fired=None if row["last_fired"] is None else int(row["last_fired"]),
    )


def _filters(
    kinds: frozenset[str] | None, source: str | None, min_rank: int
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if kinds is not None:
        clauses.append(f"kind IN ({', '.join('?' for _ in kinds)})" if kinds else "0")
        params.extend(sorted(kinds))
    if source is not None:
        clauses.append("source = ?")
        params.append(source)
    levels = [str(s) for s, rank in SEVERITY_RANK.items() if rank >= min_rank]
    clauses.append(f"severity IN ({', '.join('?' for _ in levels)})")
    params.extend(levels)
    return " AND ".join(clauses), params


class SqliteFeedStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    # EventStore

    def append(self, drafts: Sequence[FeedDraft]) -> None:
        with self._db.transaction() as conn:
            insert_feed(conn, drafts)

    def after(
        self,
        cursor: int,
        kinds: frozenset[str] | None,
        source: str | None,
        min_rank: int,
        limit: int,
    ) -> list[FeedEvent]:
        where, params = _filters(kinds, source, min_rank)
        rows = self._db.query(
            f"SELECT * FROM events WHERE id > ? AND {where} ORDER BY id LIMIT ?",
            [cursor, *params, limit],
        )
        return [_event(r) for r in rows]

    def tail(
        self,
        kinds: frozenset[str] | None,
        source: str | None,
        min_rank: int,
        limit: int,
    ) -> list[FeedEvent]:
        where, params = _filters(kinds, source, min_rank)
        rows = self._db.query(
            f"SELECT * FROM events WHERE {where} ORDER BY id DESC LIMIT ?",
            [*params, limit],
        )
        return [_event(r) for r in reversed(rows)]

    def latest_id(self) -> int:
        rows = self._db.query("SELECT COALESCE(MAX(id), 0) AS n FROM events")
        return int(rows[0]["n"])

    def oldest_id(self) -> int | None:
        rows = self._db.query("SELECT MIN(id) AS n FROM events")
        return None if rows[0]["n"] is None else int(rows[0]["n"])

    def prune(self, keep: int) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM events WHERE id <= (SELECT COALESCE(MAX(id), 0) FROM events) - ?",
                (keep,),
            )
            return int(cursor.rowcount)

    def unit(self) -> AbstractContextManager[Any]:
        return self._db.transaction()

    # AlertStore

    def add(self, alert: PriceAlert) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO price_alerts (alert_id, symbol, condition, value, mode, "
                "cooldown_ms, created, last_fired) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    alert.alert_id,
                    alert.symbol,
                    str(alert.condition),
                    str(alert.value),
                    str(alert.mode),
                    alert.cooldown_ms,
                    alert.created,
                    alert.last_fired,
                ),
            )

    def remove(self, alert_id: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM price_alerts WHERE alert_id = ?", (alert_id,))

    def alerts(self) -> list[PriceAlert]:
        rows = self._db.query("SELECT * FROM price_alerts ORDER BY created, alert_id")
        return [_alert(r) for r in rows]

    def mark_fired(self, alert_id: str, time: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE price_alerts SET last_fired = ? WHERE alert_id = ?", (time, alert_id)
            )

    def rule(self) -> NotifyRule | None:
        raw = self._meta(RULE_KEY)
        if raw is None:
            return None
        data = json.loads(raw)
        return NotifyRule(frozenset(data["kinds"]), Severity(data["min_severity"]))

    def set_rule(self, rule: NotifyRule) -> None:
        payload = {"kinds": sorted(rule.kinds), "min_severity": str(rule.min_severity)}
        self._put_meta(RULE_KEY, json.dumps(payload))

    def webhook(self) -> str | None:
        return self._meta(WEBHOOK_KEY)

    def set_webhook(self, url: str | None) -> None:
        with self._db.transaction() as conn:
            if url is None:
                conn.execute("DELETE FROM trading_meta WHERE key = ?", (WEBHOOK_KEY,))
            else:
                self._write_meta(conn, WEBHOOK_KEY, url)

    def dispatch_cursor(self) -> int | None:
        raw = self._meta(CURSOR_KEY)
        return None if raw is None else int(raw)

    def set_dispatch_cursor(self, cursor: int) -> None:
        self._put_meta(CURSOR_KEY, str(cursor))

    def _meta(self, key: str) -> str | None:
        rows = self._db.query("SELECT value FROM trading_meta WHERE key = ?", (key,))
        return str(rows[0]["value"]) if rows else None

    def _put_meta(self, key: str, value: str) -> None:
        with self._db.transaction() as conn:
            self._write_meta(conn, key, value)

    def _write_meta(self, conn: Any, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO trading_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
