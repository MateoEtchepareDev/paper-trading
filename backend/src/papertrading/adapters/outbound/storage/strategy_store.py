"""SqliteStrategyStore: named strategy versions; the code itself lives in the shared code table."""

from papertrading.adapters.outbound.storage.database import Database
from papertrading.application.ports import StrategySummary, StrategyVersion


def _version(row: dict[str, object]) -> StrategyVersion:
    return StrategyVersion(
        name=str(row["name"]),
        version=int(str(row["version"])),
        code_hash=str(row["code_hash"]),
        note=None if row["note"] is None else str(row["note"]),
        saved_at=int(str(row["saved_at"])),
    )


class SqliteStrategyStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def save(self, name: str, code_hash: str, note: str | None, saved_at: int) -> int:
        with self._db.transaction() as conn:
            latest = conn.execute(
                "SELECT version, code_hash FROM strategies WHERE name = ? "
                "ORDER BY version DESC LIMIT 1",
                (name,),
            ).fetchone()
            if latest is not None and latest["code_hash"] == code_hash:
                return int(latest["version"])
            version = 1 if latest is None else int(latest["version"]) + 1
            conn.execute(
                "INSERT INTO strategies (name, version, code_hash, note, saved_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, version, code_hash, note, saved_at),
            )
            return version

    def get(self, name: str, version: int | None) -> StrategyVersion | None:
        if version is None:
            rows = self._db.query(
                "SELECT * FROM strategies WHERE name = ? ORDER BY version DESC LIMIT 1",
                (name,),
            )
        else:
            rows = self._db.query(
                "SELECT * FROM strategies WHERE name = ? AND version = ?", (name, version)
            )
        return _version(dict(rows[0])) if rows else None

    def versions(self, name: str) -> list[StrategyVersion]:
        rows = self._db.query("SELECT * FROM strategies WHERE name = ? ORDER BY version", (name,))
        return [_version(dict(row)) for row in rows]

    def list(self) -> list[StrategySummary]:
        rows = self._db.query(
            "SELECT name, MAX(version) AS latest, COUNT(*) AS versions, "
            "MAX(saved_at) AS last_saved FROM strategies GROUP BY name ORDER BY name"
        )
        return [
            StrategySummary(
                name=str(row["name"]),
                latest=int(row["latest"]),
                versions=int(row["versions"]),
                last_saved=int(row["last_saved"]),
            )
            for row in rows
        ]

    def code_put(self, code_hash: str, code: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO code (hash, body) VALUES (?, ?)", (code_hash, code))

    def code_get(self, code_hash: str) -> str | None:
        rows = self._db.query("SELECT body FROM code WHERE hash = ?", (code_hash,))
        return str(rows[0]["body"]) if rows else None
