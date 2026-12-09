"""F25 futures journal: one row per command, per owner, in the database. The live futures
accounts are rebuilt from these rows at start. Feed events are written in the same transaction."""

from collections.abc import Sequence

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import insert_feed
from papertrading.domain.live.events import FeedDraft

JournalRow = tuple[int, str, str]  # seq, kind, payload (JSON)


class SqliteFuturesJournal:
    def __init__(self, db: Database) -> None:
        self._db = db

    def owners(self) -> list[str]:
        rows = self._db.query("SELECT DISTINCT owner FROM futures_journal ORDER BY owner")
        return [str(row["owner"]) for row in rows]

    def load(self, owner: str) -> list[JournalRow]:
        rows = self._db.query(
            "SELECT seq, kind, payload FROM futures_journal WHERE owner = ? ORDER BY seq",
            (owner,),
        )
        return [(int(row["seq"]), str(row["kind"]), str(row["payload"])) for row in rows]

    def commit(
        self,
        batches: Sequence[tuple[str, Sequence[JournalRow]]],
        drafts: Sequence[FeedDraft],
    ) -> None:
        with self._db.transaction() as conn:
            for owner, rows in batches:
                conn.executemany(
                    "INSERT INTO futures_journal (owner, seq, kind, payload) VALUES (?, ?, ?, ?)",
                    [(owner, seq, kind, payload) for seq, kind, payload in rows],
                )
            insert_feed(conn, drafts)
