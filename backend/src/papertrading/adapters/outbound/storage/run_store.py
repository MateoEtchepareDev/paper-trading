"""SqliteRunStore: runs (summary columns), run_details (blob) and the shared code table."""

from typing import Any

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.run_codec import (
    SORT_COLUMNS,
    decode_details,
    encode_details,
    error_json,
    record_from,
    row_of,
    run_columns,
)
from papertrading.application.ports import RunQuery, RunRow
from papertrading.application.runs import RunRecord, RunStatus, interrupted_error


class SqliteRunStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def save(self, record: RunRecord) -> None:
        columns = run_columns(record)
        names = list(columns)
        placeholders = ", ".join("?" for _ in names)
        updates = ", ".join(f"{name} = excluded.{name}" for name in names if name != "run_id")
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO code (hash, body) VALUES (?, ?)",
                (columns["code_hash"], record.request.code),
            )
            conn.execute(
                f"INSERT INTO runs ({', '.join(names)}) VALUES ({placeholders}) "
                f"ON CONFLICT (run_id) DO UPDATE SET {updates}",
                [columns[name] for name in names],
            )
            conn.execute(
                "INSERT INTO run_details (run_id, body) VALUES (?, ?) "
                "ON CONFLICT (run_id) DO UPDATE SET body = excluded.body",
                (record.run_id, encode_details(record)),
            )

    def get(self, run_id: str) -> RunRecord | None:
        rows = self._db.query(
            "SELECT runs.*, run_details.body AS details, code.body AS code "
            "FROM runs "
            "JOIN run_details ON run_details.run_id = runs.run_id "
            "JOIN code ON code.hash = runs.code_hash "
            "WHERE runs.run_id = ?",
            (run_id,),
        )
        if not rows:
            return None
        row = rows[0]
        columns: dict[str, Any] = dict(row)
        return record_from(columns, decode_details(row["details"]), row["code"])

    def search(self, query: RunQuery) -> tuple[list[RunRow], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if query.symbol is not None:
            clauses.append("symbol = ?")
            params.append(query.symbol)
        if query.timeframe is not None:
            clauses.append("timeframe = ?")
            params.append(query.timeframe)
        if query.strategy is not None:
            clauses.append("strategy = ?")
            params.append(query.strategy)
        if query.status is not None:
            clauses.append("status = ?")
            params.append(query.status)
        if query.sweep_id is not None:
            clauses.append("sweep_id = ?")
            params.append(query.sweep_id)
        if query.min_round_trips is not None:
            clauses.append("round_trips >= ?")
            params.append(query.min_round_trips)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        column = SORT_COLUMNS[query.sort]
        direction = "DESC" if query.descending else "ASC"
        total_rows = self._db.query(f"SELECT COUNT(*) AS n FROM runs {where}", params)
        rows = self._db.query(
            f"SELECT * FROM runs {where} "
            f"ORDER BY ({column} IS NULL), {column} {direction}, created DESC, run_id "
            "LIMIT ? OFFSET ?",
            [*params, query.limit, query.offset],
        )
        return [row_of(dict(row)) for row in rows], int(total_rows[0]["n"])

    def mark_interrupted(self) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE runs SET status = ?, error = ? WHERE status IN (?, ?)",
                (
                    str(RunStatus.FAILED),
                    error_json(interrupted_error()),
                    str(RunStatus.QUEUED),
                    str(RunStatus.RUNNING),
                ),
            )
            return cursor.rowcount
