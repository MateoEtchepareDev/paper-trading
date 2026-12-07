"""F08 tester checks (adapters: Parquet store, symbol cache, real Binance for network tests)."""

import json
import os
import time
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from papertrading.adapters.outbound.market_data.binance_rules import parse_symbol_info
from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.storage.candle_store import ParquetCandleStore
from papertrading.adapters.outbound.storage.symbol_store import JsonSymbolInfoStore
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.domain.errors import DomainError
from papertrading.domain.exchange.rules import validate_order
from papertrading.domain.models import Candle, OrderRequest, OrderType, Side, TimeInForce

HOUR = TIMEFRAME_MS["1h"]
MIN = TIMEFRAME_MS["1m"]
DAY = 24 * HOUR
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "binance_exchange_info_sample.json"


def _fixture_symbols() -> dict[str, Any]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return {item["symbol"]: parse_symbol_info(item) for item in data["symbols"]}


def _c(t: int, price: float = 100.0) -> Candle:
    return Candle(t=t, o=price, h=price + 1.0, l=price - 1.0, c=price + 0.5, v=3.0)


# ---------- AC4 / probe 6: Parquet file format, merge, coverage, fingerprint ----------


def test_probe6_parquet_schema_sorted_unique(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    t0 = 1_700_000_000_000 // HOUR * HOUR
    store.write("binance", "BTCUSDT", "1h", [_c(t0 + 2 * HOUR), _c(t0), _c(t0 + HOUR)])
    path = tmp_path / "candles" / "binance" / "BTCUSDT" / "1h.parquet"
    assert path.exists()
    table = pq.read_table(path)
    assert table.column_names == ["t", "o", "h", "l", "c", "v"]
    assert [str(table.schema.field(n).type) for n in table.column_names] == [
        "int64",
        "double",
        "double",
        "double",
        "double",
        "double",
    ]
    t = table.column("t").to_pylist()
    assert t == sorted(t) and len(set(t)) == len(t)
    assert not (path.parent / "1h.parquet.tmp").exists()


def test_merge_dedupes_by_t_and_keeps_new_value(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    t0 = 1_700_000_000_000 // HOUR * HOUR
    store.write("binance", "BTCUSDT", "1h", [_c(t0), _c(t0 + HOUR, 10.0)])
    store.write("binance", "BTCUSDT", "1h", [_c(t0 + HOUR, 20.0), _c(t0 + 2 * HOUR)])
    rows = store.read("binance", "BTCUSDT", "1h", t0, t0 + 3 * HOUR)
    assert [c.t for c in rows] == [t0, t0 + HOUR, t0 + 2 * HOUR]
    assert rows[1].o == 20.0
    assert store.coverage("binance", "BTCUSDT", "1h") == [(t0, t0 + 3 * HOUR)]


def test_coverage_reports_runs_and_fingerprint_changes_with_one_candle(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    t0 = 1_700_000_000_000 // HOUR * HOUR
    store.write("binance", "BTCUSDT", "1h", [_c(t0 + i * HOUR) for i in range(3)])
    store.write("binance", "BTCUSDT", "1h", [_c(t0 + i * HOUR) for i in range(6, 8)])
    assert store.coverage("binance", "BTCUSDT", "1h") == [
        (t0, t0 + 3 * HOUR),
        (t0 + 6 * HOUR, t0 + 8 * HOUR),
    ]
    fp1 = store.fingerprint("binance", "BTCUSDT", "1h", t0, t0 + 10 * HOUR)
    assert fp1 == store.fingerprint("binance", "BTCUSDT", "1h", t0, t0 + 10 * HOUR)
    store.write("binance", "BTCUSDT", "1h", [_c(t0 + HOUR, 100.25)])
    fp2 = store.fingerprint("binance", "BTCUSDT", "1h", t0, t0 + 10 * HOUR)
    assert fp1 != fp2
    assert len(fp1) == 64


def test_interrupted_write_before_rename_keeps_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ParquetCandleStore(tmp_path)
    t0 = 1_700_000_000_000 // HOUR * HOUR
    store.write("binance", "BTCUSDT", "1h", [_c(t0), _c(t0 + HOUR)])
    before = store.read("binance", "BTCUSDT", "1h", t0, t0 + 5 * HOUR)

    def boom(*_args: object, **_kw: object) -> None:
        raise OSError("simulated crash before rename")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        store.write("binance", "BTCUSDT", "1h", [_c(t0 + 2 * HOUR)])
    monkeypatch.undo()
    assert store.read("binance", "BTCUSDT", "1h", t0, t0 + 5 * HOUR) == before


def test_list_skips_tmp_and_reports_gaps(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    t0 = 1_700_000_000_000 // HOUR * HOUR
    store.write("binance", "BTCUSDT", "1h", [_c(t0 + i * HOUR) for i in (0, 1, 4)])
    (tmp_path / "candles" / "binance" / "BTCUSDT" / "1h.parquet.tmp").write_bytes(b"junk")
    infos = store.list()
    assert len(infos) == 1
    info = infos[0]
    assert (info.start, info.end, info.candles, info.gaps) == (t0, t0 + 5 * HOUR, 3, 1)


def test_unsafe_names_rejected(tmp_path: Path) -> None:
    store = ParquetCandleStore(tmp_path)
    with pytest.raises(ValueError):
        store.read("binance", "../evil", "1h", 0, 1)


# ---------- AC4/AC5: symbol cache round-trip ----------


def test_symbol_store_roundtrip_preserves_decimals(tmp_path: Path) -> None:
    store = JsonSymbolInfoStore(tmp_path)
    symbols = _fixture_symbols()
    fees: dict[str, Any] = {}
    store.save("binance", symbols, fees, 12345)
    loaded = store.load("binance")
    assert loaded is not None
    got_symbols, got_fees, fetched = loaded
    assert fetched == 12345
    assert got_symbols == symbols
    assert got_fees == {}
    assert JsonSymbolInfoStore(tmp_path).load("nope") is None


# ---------- network probes 1-3, 8 (real Binance public endpoints) ----------


def _real_service(tmp_path: Path) -> tuple[MarketDataService, CcxtBinanceSource]:
    source = CcxtBinanceSource()
    svc = MarketDataService(
        source,
        ParquetCandleStore(tmp_path),
        JsonSymbolInfoStore(tmp_path),
        clock=lambda: int(time.time() * 1000),
    )
    return svc, source


@pytest.mark.network
async def test_probe1_real_10_day_download_extend_and_fingerprint(tmp_path: Path) -> None:
    svc, source = _real_service(tmp_path)
    now = await source.now()
    end = now - now % HOUR - 2 * DAY
    start = end - 10 * DAY

    r1 = await svc.download("BTCUSDT", "1h", start, end)
    assert r1.downloaded == 240, r1
    assert r1.gaps == [] and r1.warnings == []
    loaded1 = svc.load("BTCUSDT", "1h", start, end)
    assert len(loaded1.candles) == 240 and loaded1.gaps == []
    fp_first = loaded1.fingerprint

    r2 = await svc.download("BTCUSDT", "1h", start, end)
    assert r2.downloaded == 0 and r2.already_stored == 240

    r3 = await svc.download("BTCUSDT", "1h", start, end + 2 * DAY)
    assert r3.downloaded == 48, r3
    assert r3.gaps == [] and r3.warnings == []
    assert svc.load("BTCUSDT", "1h", start, end).fingerprint == fp_first

    infos = [i for i in svc.list() if i.symbol == "BTCUSDT" and i.timeframe == "1h"]
    assert len(infos) == 1
    info = infos[0]
    assert info.exchange == "binance"
    assert info.start == start
    assert info.end == end + 2 * DAY
    assert info.candles == 288
    assert info.gaps == 0


@pytest.mark.network
async def test_probe2_real_1m_never_stores_open_minute(tmp_path: Path) -> None:
    svc, source = _real_service(tmp_path)
    now = await source.now()
    current_minute = now - now % MIN
    start = current_minute - 3 * HOUR
    report = await svc.download("BTCUSDT", "1m", start, now)
    assert report.end == current_minute
    stored = svc.load("BTCUSDT", "1m", start, now).candles
    assert stored, "expected candles for last 3 hours"
    last_t = stored[-1].t
    assert last_t + MIN <= current_minute
    assert all(c.t < current_minute for c in stored)
    assert report.gaps == [] or all(g[1] <= current_minute for g in report.gaps)


@pytest.mark.network
async def test_probe3_real_symbols_filters_and_validate_order(tmp_path: Path) -> None:
    svc, _source = _real_service(tmp_path)
    symbols = await svc.symbols()
    info = symbols["BTCUSDT"]
    assert info.price_filter.tick_size > 0
    assert info.lot_size.step_size > 0
    assert info.lot_size.min_qty > 0
    assert info.notional is not None and info.notional.min_notional > 0
    assert info.status == "TRADING"
    assert OrderType.LIMIT in info.order_types
    assert info.base_asset == "BTC" and info.quote_asset == "USDT"

    # Reference price: the last stored 1m close, rounded to tick.
    await svc.download("BTCUSDT", "1m", int(time.time() * 1000) - 10 * MIN, int(time.time() * 1000))
    now = int(time.time() * 1000)
    closes = svc.load("BTCUSDT", "1m", now - 10 * MIN, now).candles
    assert closes, "no recent 1m candle to use as reference price"
    tick = info.price_filter.tick_size
    price = (Decimal(str(closes[-1].c)) / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    step = info.lot_size.step_size
    min_qty = max(info.lot_size.min_qty, info.notional.min_notional * Decimal("1.1") / price)
    qty = (min_qty / step).to_integral_value(rounding=ROUND_CEILING) * step
    req = OrderRequest(
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT,
        quantity=qty,
        price=price,
        time_in_force=TimeInForce.GTC,
    )
    validate_order(req, info, price)  # must not raise


@pytest.mark.network
async def test_probe4_real_unknown_symbol(tmp_path: Path) -> None:
    svc, _source = _real_service(tmp_path)
    with pytest.raises(DomainError) as exc:
        await svc.download("BTCUSTD", "1h", 0, HOUR)
    assert exc.value.info.code == "unknown_symbol"
    assert exc.value.info.hint is not None and "BTCUSDT" in exc.value.info.hint
