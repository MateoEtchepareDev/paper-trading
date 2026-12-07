import json
import os
from decimal import Decimal
from pathlib import Path

import pytest

from papertrading.adapters.outbound.market_data.binance_rules import parse_symbol_info
from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.adapters.outbound.storage.symbol_store import JsonSymbolInfoStore
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.domain.exchange.fees import FeeSchedule
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle

HOUR = TIMEFRAME_MS["1h"]
T0 = 1_700_000_000_000 - (1_700_000_000_000 % HOUR)
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "binance_exchange_info_sample.json"


def _candles(count: int, price: float = 100.0) -> list[Candle]:
    return [
        Candle(t=T0 + i * HOUR, o=price, h=price + 1, l=price - 1, c=price, v=5.0)
        for i in range(count)
    ]


def test_write_then_read_range(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    store.write("binance", "BTCUSDT", "1h", _candles(6))
    rows = store.read("binance", "BTCUSDT", "1h", T0 + 2 * HOUR, T0 + 5 * HOUR)
    assert [c.t for c in rows] == [T0 + 2 * HOUR, T0 + 3 * HOUR, T0 + 4 * HOUR]
    assert rows[0] == _candles(6)[2]
    assert (tmp_path / "candles" / "binance" / "BTCUSDT" / "1h.parquet").exists()


def test_merge_dedupes_by_time_and_keeps_order(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    store.write("binance", "BTCUSDT", "1h", _candles(3))
    store.write("binance", "BTCUSDT", "1h", [*_candles(2)[:0], *_candles(5, price=200.0)[2:]])
    rows = store.read("binance", "BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    assert [c.t for c in rows] == [T0 + i * HOUR for i in range(5)]
    assert rows[0].o == 100.0
    assert rows[2].o == 200.0


def test_coverage_lists_contiguous_runs(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    store.write("binance", "BTCUSDT", "1h", _candles(3))
    store.write("binance", "BTCUSDT", "1h", _candles(2)[:0] + _candles(7)[5:])
    assert store.coverage("binance", "BTCUSDT", "1h") == [
        (T0, T0 + 3 * HOUR),
        (T0 + 5 * HOUR, T0 + 7 * HOUR),
    ]
    assert store.coverage("binance", "ETHBTC", "1h") == []


def test_fingerprint_is_stable_and_detects_one_changed_candle(tmp_path: Path) -> None:
    first = ParquetCandleStore(tmp_path / "a")
    second = ParquetCandleStore(tmp_path / "b")
    first.write("binance", "BTCUSDT", "1h", _candles(72))
    second.write("binance", "BTCUSDT", "1h", _candles(72))
    end = T0 + 72 * HOUR
    fp = first.fingerprint("binance", "BTCUSDT", "1h", T0, end)
    assert fp == first.fingerprint("binance", "BTCUSDT", "1h", T0, end)
    assert fp == second.fingerprint("binance", "BTCUSDT", "1h", T0, end)
    changed = [*_candles(71), Candle(t=T0 + 71 * HOUR, o=100.0, h=101.0, l=99.0, c=100.0, v=5.5)]
    second.write("binance", "BTCUSDT", "1h", changed)
    assert second.fingerprint("binance", "BTCUSDT", "1h", T0, end) != fp


def test_list_reports_datasets_with_gap_count(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    store.write("binance", "BTCUSDT", "1h", [*_candles(3), Candle(T0 + 5 * HOUR, 1, 1, 1, 1, 1)])
    infos = store.list()
    assert len(infos) == 1
    info = infos[0]
    assert (info.exchange, info.symbol, info.timeframe) == ("binance", "BTCUSDT", "1h")
    assert (info.start, info.end, info.candles, info.gaps) == (T0, T0 + 6 * HOUR, 4, 1)


def test_interrupted_write_leaves_old_file_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ParquetCandleStore(tmp_path)
    store.write("binance", "BTCUSDT", "1h", _candles(3, price=100.0))
    before = store.read("binance", "BTCUSDT", "1h", T0, T0 + 10 * HOUR)

    def broken_replace(src: str, dst: str) -> None:
        raise OSError("simulated crash before rename")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(OSError):
        store.write("binance", "BTCUSDT", "1h", _candles(10, price=500.0))
    monkeypatch.undo()
    assert store.read("binance", "BTCUSDT", "1h", T0, T0 + 10 * HOUR) == before


def test_unsafe_dataset_name_is_rejected(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    with pytest.raises(ValueError):
        store.read("binance", "../etc", "1h", T0, T0 + HOUR)


def _symbols() -> dict[str, SymbolInfo]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    infos = [parse_symbol_info(item) for item in data["symbols"]]
    return {info.symbol: info for info in infos}


def test_symbol_store_round_trip(tmp_path: Path) -> None:
    store = JsonSymbolInfoStore(tmp_path)
    assert store.load("binance") is None
    symbols = _symbols()
    fees = {"BTCUSDT": FeeSchedule(maker=Decimal("0.00075"), taker=Decimal("0.00075"))}
    store.save("binance", symbols, fees, fetched_at=123)
    loaded = store.load("binance")
    assert loaded is not None
    loaded_symbols, loaded_fees, fetched_at = loaded
    assert loaded_symbols == symbols
    assert loaded_fees == fees
    assert fetched_at == 123
    assert '"tick_size": "0.01000000"' in (tmp_path / "symbols" / "binance.json").read_text(
        encoding="utf-8"
    )


def test_symbol_store_interrupted_write_keeps_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = JsonSymbolInfoStore(tmp_path)
    store.save("binance", {}, {}, fetched_at=1)

    def broken_replace(src: str, dst: str) -> None:
        raise OSError("simulated crash")

    monkeypatch.setattr(os, "replace", broken_replace)
    with pytest.raises(OSError):
        store.save("binance", {}, {}, fetched_at=2)
    monkeypatch.undo()
    assert store.load("binance") == ({}, {}, 1)
