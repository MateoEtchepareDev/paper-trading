"""Saved TWAP and VP algo orders (F26 B1). The whole state is one JSON body per order, saved after
each change, so a restart resumes from the last saved minute."""

import json
from collections.abc import Mapping
from typing import Any

from papertrading.adapters.outbound.storage.database import Database


class SqliteAlgoStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def save(self, record: Mapping[str, Any]) -> None:
        market = "futures" if record["futures"] else "spot"
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO algo_orders (algo_id, market, status, body) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(algo_id) DO UPDATE SET status = excluded.status, "
                "body = excluded.body",
                (int(record["algo_id"]), market, str(record["status"]), json.dumps(dict(record))),
            )

    def load_all(self) -> list[dict[str, Any]]:
        rows = self._db.query("SELECT body FROM algo_orders ORDER BY algo_id")
        return [json.loads(row["body"]) for row in rows]
