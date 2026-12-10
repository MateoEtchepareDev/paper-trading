"""F28 phase B: the funding arbitrage bots, one row per bot: its settings (config) and its legs'
state (state), both JSON. A bot's row is saved in the same transaction as its spot-wallet change
(see FundingArbLive)."""

import json
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager
from typing import Any

from papertrading.adapters.outbound.storage.database import Database

_ACTIVE = ("waiting", "open", "kept")


class SqliteFundingArbStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def unit(self) -> AbstractContextManager[object]:
        """One transaction: a save made inside it commits with the wallet change."""
        return self._db.transaction()

    def save(
        self,
        bot_id: str,
        symbol: str,
        status: str,
        config: Mapping[str, Any],
        state: Mapping[str, Any],
        now: int,
    ) -> None:
        payload = (json.dumps(config, sort_keys=True), json.dumps(state, sort_keys=True))
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO funding_arb_bots (bot_id, symbol, status, config, state, created, "
                "updated) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(bot_id) DO UPDATE SET "
                "status = excluded.status, config = excluded.config, state = excluded.state, "
                "updated = excluded.updated",
                (bot_id, symbol, status, payload[0], payload[1], now, now),
            )

    def load(self, bot_id: str) -> "BotRecord | None":
        rows = self._db.query("SELECT * FROM funding_arb_bots WHERE bot_id = ?", (bot_id,))
        return _record(rows[0]) if rows else None

    def active(self) -> Iterator["BotRecord"]:
        """Every bot that still holds a leg or is waiting to open one, oldest first."""
        marks = ",".join("?" for _ in _ACTIVE)
        rows = self._db.query(
            f"SELECT * FROM funding_arb_bots WHERE status IN ({marks}) ORDER BY created",
            _ACTIVE,
        )
        return (_record(row) for row in rows)

    def all(self) -> list["BotRecord"]:
        return [
            _record(row)
            for row in self._db.query("SELECT * FROM funding_arb_bots ORDER BY created")
        ]


class BotRecord:
    """A stored bot: its id, symbol, status, config and state, as saved."""

    def __init__(
        self,
        bot_id: str,
        symbol: str,
        status: str,
        config: dict[str, Any],
        state: dict[str, Any],
        created: int,
        updated: int,
    ) -> None:
        self.bot_id = bot_id
        self.symbol = symbol
        self.status = status
        self.config = config
        self.state = state
        self.created = created
        self.updated = updated


def _record(row: Any) -> BotRecord:
    return BotRecord(
        bot_id=str(row["bot_id"]),
        symbol=str(row["symbol"]),
        status=str(row["status"]),
        config=json.loads(str(row["config"])),
        state=json.loads(str(row["state"])),
        created=int(row["created"]),
        updated=int(row["updated"]),
    )
