from __future__ import annotations

import hashlib
import os
import re
import struct
from collections.abc import Iterable, Sequence
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from papertrading.application.ports import TIMEFRAME_MS, DatasetInfo
from papertrading.domain.market.calendar import session_gaps
from papertrading.domain.market.stocks import VENUE_YAHOO
from papertrading.domain.models import Candle

_SCHEMA = pa.schema(
    [
        ("t", pa.int64()),
        ("o", pa.float64()),
        ("h", pa.float64()),
        ("l", pa.float64()),
        ("c", pa.float64()),
        ("v", pa.float64()),
    ]
)
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
_CANDLE_STRUCT = struct.Struct("<q5d")


def fingerprint_candles(candles: Iterable[Candle]) -> str:
    digest = hashlib.sha256()
    for candle in candles:
        digest.update(
            _CANDLE_STRUCT.pack(candle.t, candle.o, candle.h, candle.l, candle.c, candle.v)
        )
    return digest.hexdigest()


def runs_of(times: Sequence[int], step: int) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    for t in times:
        if runs and runs[-1][1] == t:
            runs[-1] = (runs[-1][0], t + step)
        else:
            runs.append((t, t + step))
    return runs


class ParquetCandleStore:
    def __init__(self, data_dir: Path) -> None:
        self._root = data_dir / "candles"

    def read(
        self, exchange: str, symbol: str, timeframe: str, start: int, end: int
    ) -> list[Candle]:
        candles = self._load(exchange, symbol, timeframe)
        return [c for c in candles if start <= c.t < end]

    def write(self, exchange: str, symbol: str, timeframe: str, candles: Sequence[Candle]) -> None:
        merged = {c.t: c for c in self._load(exchange, symbol, timeframe)}
        merged.update((c.t, c) for c in candles)
        ordered = [merged[t] for t in sorted(merged)]
        path = self._path(exchange, symbol, timeframe)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        pq.write_table(_to_table(ordered), tmp)
        os.replace(tmp, path)

    def coverage(self, exchange: str, symbol: str, timeframe: str) -> list[tuple[int, int]]:
        times = [c.t for c in self._load(exchange, symbol, timeframe)]
        return runs_of(times, TIMEFRAME_MS[timeframe])

    def fingerprint(self, exchange: str, symbol: str, timeframe: str, start: int, end: int) -> str:
        return fingerprint_candles(self.read(exchange, symbol, timeframe, start, end))

    def list(self) -> list[DatasetInfo]:
        if not self._root.is_dir():
            return []
        infos: list[DatasetInfo] = []
        for path in sorted(self._root.glob("*/*/*.parquet")):
            exchange, symbol, timeframe = path.parent.parent.name, path.parent.name, path.stem
            candles = self._load(exchange, symbol, timeframe)
            runs = runs_of([c.t for c in candles], TIMEFRAME_MS[timeframe])
            if not runs:
                continue
            infos.append(
                DatasetInfo(
                    exchange=exchange,
                    symbol=symbol,
                    timeframe=timeframe,
                    start=runs[0][0],
                    end=runs[-1][1],
                    candles=len(candles),
                    gaps=_count_gaps(exchange, candles, timeframe, runs),
                )
            )
        return infos

    def _path(self, exchange: str, symbol: str, timeframe: str) -> Path:
        for part in (exchange, symbol, timeframe):
            if not _SAFE_NAME.match(part):
                raise ValueError(f"unsafe dataset name: {part!r}")
        if timeframe not in TIMEFRAME_MS:
            raise ValueError(f"unknown timeframe: {timeframe!r}")
        return self._root / exchange / symbol / f"{timeframe}.parquet"

    def _load(self, exchange: str, symbol: str, timeframe: str) -> list[Candle]:
        path = self._path(exchange, symbol, timeframe)
        if not path.exists():
            return []
        table = pq.read_table(path)
        return [
            Candle(
                t=int(row["t"]),
                o=float(row["o"]),
                h=float(row["h"]),
                l=float(row["l"]),
                c=float(row["c"]),
                v=float(row["v"]),
            )
            for row in table.to_pylist()
        ]


def _to_table(candles: Sequence[Candle]) -> pa.Table:
    columns = {
        "t": [c.t for c in candles],
        "o": [c.o for c in candles],
        "h": [c.h for c in candles],
        "l": [c.l for c in candles],
        "c": [c.c for c in candles],
        "v": [c.v for c in candles],
    }
    return pa.table(columns, schema=_SCHEMA)


def _count_gaps(
    exchange: str, candles: Sequence[Candle], timeframe: str, runs: list[tuple[int, int]]
) -> int:
    """Gaps of a stored dataset: between runs for crypto, missing session candles for stocks."""
    if exchange != VENUE_YAHOO:
        return len(runs) - 1
    times = [c.t for c in candles]
    return len(session_gaps(times, timeframe, runs[0][0], runs[-1][1], TIMEFRAME_MS[timeframe]))
