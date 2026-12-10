"""F28 margin journal: one row per command, per owner (cross, or one isolated pair), in the
database. An account is rebuilt from its rows at start. The spot-wallet change, when a command
moves funds, is saved in the same transaction (see PaperBook.write)."""

from collections.abc import Sequence

from papertrading.adapters.outbound.storage.database import Database

JournalRow = tuple[int, str, str]  # seq, kind, payload (JSON)


class SqliteMarginJournal:
    def __init__(self, db: Database) -> None:
        self._db = db

    def owners(self) -> list[str]:
        rows = self._db.query("SELECT DISTINCT owner FROM margin_journal ORDER BY owner")
        return [str(row["owner"]) for row in rows]

    def load(self, owner: str) -> list[JournalRow]:
        rows = self._db.query(
            "SELECT seq, kind, payload FROM margin_journal WHERE owner = ? ORDER BY seq",
            (owner,),
        )
        return [(int(row["seq"]), str(row["kind"]), str(row["payload"])) for row in rows]

    def append(self, owner: str, rows: Sequence[JournalRow]) -> None:
        """Write rows inside the open transaction, or in one of its own."""
        with self._db.transaction() as conn:
            conn.executemany(
                "INSERT INTO margin_journal (owner, seq, kind, payload) VALUES (?, ?, ?, ?)",
                [(owner, seq, kind, payload) for seq, kind, payload in rows],
            )
