"""In-memory run and strategy stores with the same rules as the SQLite ones (for tests)."""

from dataclasses import dataclass, replace

from papertrading.adapters.outbound.storage.run_codec import SORT_COLUMNS, row_of, run_columns
from papertrading.application.ports import (
    AttemptKey,
    AttemptRow,
    LookRow,
    RunQuery,
    RunRow,
    StrategySummary,
    StrategyVersion,
)
from papertrading.application.runs import RunRecord, RunStatus, interrupted_error


class MemoryRunStore:
    def __init__(self) -> None:
        self._records: dict[str, RunRecord] = {}

    def save(self, record: RunRecord) -> None:
        self._records[record.run_id] = replace(record)

    def get(self, run_id: str) -> RunRecord | None:
        record = self._records.get(run_id)
        return None if record is None else replace(record)

    def search(self, query: RunQuery) -> tuple[list[RunRow], int]:
        rows = [row_of(run_columns(record)) for record in self._records.values()]
        rows = [row for row in rows if _matches(row, query)]
        # Same order as SQL: nulls last, then the sort key, then created desc, then run_id.
        rows.sort(key=lambda row: row.run_id)
        rows.sort(key=lambda row: row.created, reverse=True)
        attribute = SORT_COLUMNS[query.sort]
        present = [row for row in rows if getattr(row, attribute) is not None]
        missing = [row for row in rows if getattr(row, attribute) is None]
        present.sort(key=lambda row: getattr(row, attribute), reverse=query.descending)
        ordered = present + missing
        return ordered[query.offset : query.offset + query.limit], len(ordered)

    def mark_interrupted(self) -> int:
        count = 0
        for run_id, record in list(self._records.items()):
            if record.status in (RunStatus.QUEUED, RunStatus.RUNNING):
                self._records[run_id] = replace(
                    record, status=RunStatus.FAILED, error=interrupted_error()
                )
                count += 1
        return count


def _matches(row: RunRow, query: RunQuery) -> bool:
    if query.symbol is not None and row.symbol != query.symbol:
        return False
    if query.timeframe is not None and row.timeframe != query.timeframe:
        return False
    if query.strategy is not None and row.strategy != query.strategy:
        return False
    if query.status is not None and row.status != query.status:
        return False
    if query.min_round_trips is None:
        return True
    return row.round_trips is not None and row.round_trips >= query.min_round_trips


class MemoryStrategyStore:
    def __init__(self) -> None:
        self._versions: dict[str, list[StrategyVersion]] = {}
        self._code: dict[str, str] = {}

    def save(self, name: str, code_hash: str, note: str | None, saved_at: int) -> int:
        versions = self._versions.setdefault(name, [])
        if versions and versions[-1].code_hash == code_hash:
            return versions[-1].version
        version = len(versions) + 1
        versions.append(StrategyVersion(name, version, code_hash, note, saved_at))
        return version

    def get(self, name: str, version: int | None) -> StrategyVersion | None:
        versions = self._versions.get(name, [])
        if not versions:
            return None
        if version is None:
            return versions[-1]
        return versions[version - 1] if 1 <= version <= len(versions) else None

    def versions(self, name: str) -> list[StrategyVersion]:
        return list(self._versions.get(name, []))

    def list(self) -> list[StrategySummary]:
        return [
            StrategySummary(name, versions[-1].version, len(versions), versions[-1].saved_at)
            for name, versions in sorted(self._versions.items())
        ]

    def code_put(self, code_hash: str, code: str) -> None:
        self._code.setdefault(code_hash, code)

    def code_get(self, code_hash: str) -> str | None:
        return self._code.get(code_hash)


@dataclass(frozen=True, slots=True)
class _Attempt:
    epoch: int
    key: AttemptKey
    symbol: str
    timeframe: str
    start: int
    end: int
    sharpe: float | None
    run_id: str


class MemoryGuardStore:
    """Same rules as SqliteGuardStore: one attempt per key and period in an epoch."""

    def __init__(self) -> None:
        self._settings: dict[str, str] = {}
        self._attempts: dict[tuple[object, ...], _Attempt] = {}
        self._cutoffs: dict[tuple[str, str], int] = {}
        self._looks: list[tuple[str, str, int, AttemptKey, str]] = []

    def get_setting(self, key: str) -> str | None:
        return self._settings.get(key)

    def set_setting(self, key: str, value: str) -> None:
        self._settings[key] = value

    def add_attempt(
        self,
        epoch: int,
        key: AttemptKey,
        symbol: str,
        timeframe: str,
        start: int,
        end: int,
        sharpe: float | None,
        run_id: str,
        created: int,
    ) -> None:
        identity = (epoch, key, symbol, timeframe, start, end)
        self._attempts.setdefault(
            identity, _Attempt(epoch, key, symbol, timeframe, start, end, sharpe, run_id)
        )

    def attempts_overlapping(
        self, epoch: int, symbol: str, timeframe: str, start: int, end: int
    ) -> list[AttemptRow]:
        return [
            AttemptRow(sharpe=item.sharpe, run_id=item.run_id)
            for item in self._attempts.values()
            if item.epoch == epoch
            and item.symbol == symbol
            and item.timeframe == timeframe
            and item.start < end
            and start < item.end
        ]

    def cutoff_get(self, symbol: str, timeframe: str) -> int | None:
        return self._cutoffs.get((symbol, timeframe))

    def cutoff_put(self, symbol: str, timeframe: str, cutoff: int, created: int) -> None:
        self._cutoffs.setdefault((symbol, timeframe), cutoff)

    def cutoffs(self) -> list[tuple[str, str, int]]:
        return sorted((sym, tf, cut) for (sym, tf), cut in self._cutoffs.items())

    def cutoffs_clear(self) -> None:
        self._cutoffs.clear()

    def look_add(
        self,
        symbol: str,
        timeframe: str,
        cutoff: int,
        key: AttemptKey,
        source_run_id: str,
        holdout_run_id: str,
        created: int,
    ) -> None:
        self._looks.append((symbol, timeframe, cutoff, key, source_run_id))

    def looks(self, symbol: str, timeframe: str, cutoff: int) -> list[LookRow]:
        return [
            LookRow(run_id=run_id, key=key)
            for sym, tf, cut, key, run_id in self._looks
            if (sym, tf, cut) == (symbol, timeframe, cutoff)
        ]
