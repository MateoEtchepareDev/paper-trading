"""F08 tester checks (application layer, fakes only, no network)."""

import json
from pathlib import Path

import pytest

from application.fakes import (
    HOUR,
    FakeClock,
    FakeSource,
    MemoryCandleStore,
    MemorySymbolStore,
    candle,
    series,
)
from papertrading.adapters.outbound.market_data.binance_rules import parse_symbol_info
from papertrading.application.market_data import MarketDataService
from papertrading.application.ports import TIMEFRAME_MS
from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.models import Candle

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "adapters"
    / "fixtures"
    / "binance_exchange_info_sample.json"
)
T0 = 1_700_000_000_000 // HOUR * HOUR
NOW = T0 + 100 * HOUR


def _symbols() -> dict[str, object]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return {item["symbol"]: parse_symbol_info(item) for item in data["symbols"]}


def _service(
    source: FakeSource, clock_ms: int = NOW, max_age: int = 24 * HOUR
) -> MarketDataService:
    return MarketDataService(
        source, MemoryCandleStore(), MemorySymbolStore(), FakeClock(clock_ms), max_age
    )


async def test_probe4_unknown_symbol_hint_lists_btcusdt() -> None:
    source = FakeSource(_symbols(), NOW)  # type: ignore[arg-type]
    svc = _service(source)
    with pytest.raises(DomainError) as exc:
        await svc.download("BTCUSTD", "1h", T0, T0 + 10 * HOUR)
    info = exc.value.info
    assert info.code == ErrorCode.UNKNOWN_SYMBOL
    assert info.hint is not None and "BTCUSDT" in info.hint
    assert source.fetch_calls == []


async def test_probe5_bad_timeframe_is_shape_error() -> None:
    source = FakeSource(_symbols(), NOW)  # type: ignore[arg-type]
    svc = _service(source)
    with pytest.raises(DomainError) as dl:
        await svc.download("BTCUSDT", "2h", T0, T0 + 10 * HOUR)
    assert dl.value.info.code == ErrorCode.ORDER_SHAPE
    assert dl.value.info.location == "timeframe"
    assert "1m, 5m, 15m, 1h, 4h, 1d" in (dl.value.info.hint or "")
    with pytest.raises(DomainError) as ld:
        svc.load("BTCUSDT", "2h", T0, T0 + 10 * HOUR)
    assert ld.value.info.location == "timeframe"


async def test_probe7_bad_candles_dropped_and_reported() -> None:
    source = FakeSource(_symbols(), NOW)  # type: ignore[arg-type]
    good = series(T0, 5)
    bad_high = Candle(t=T0 + 5 * HOUR, o=100.0, h=99.0, l=98.0, c=100.5, v=1.0)  # h < c
    unaligned = Candle(t=T0 + 6 * HOUR + 1, o=100.0, h=101.0, l=99.0, c=100.5, v=1.0)
    dup = Candle(t=T0 + 2 * HOUR, o=50.0, h=51.0, l=49.0, c=50.5, v=1.0)  # same t as good[2]
    source.add("BTCUSDT", "1h", [*good, bad_high, unaligned, dup])
    svc = _service(source)
    report = await svc.download("BTCUSDT", "1h", T0, T0 + 7 * HOUR)
    assert report.downloaded == 5
    loaded = svc.load("BTCUSDT", "1h", T0, T0 + 7 * HOUR)
    assert [c.t for c in loaded.candles] == [c.t for c in good]
    assert loaded.candles[2].o == good[2].o  # first occurrence kept, not the duplicate
    joined = " | ".join(report.warnings)
    assert "high below open or close" in joined
    assert "time not aligned" in joined
    assert "duplicate" in joined
    assert "3 candle(s)" not in joined  # each reason counted separately
    assert len(report.warnings) == 3


async def test_negative_volume_and_low_above_close_dropped() -> None:
    source = FakeSource(_symbols(), NOW)  # type: ignore[arg-type]
    neg_v = Candle(t=T0, o=100.0, h=101.0, l=99.0, c=100.5, v=-1.0)
    low_bad = Candle(t=T0 + HOUR, o=100.0, h=101.0, l=100.4, c=100.5, v=1.0)
    source.add("BTCUSDT", "1h", [neg_v, low_bad, candle(T0 + 2 * HOUR)])
    svc = _service(source)
    report = await svc.download("BTCUSDT", "1h", T0, T0 + 3 * HOUR)
    assert report.downloaded == 1
    assert len(report.warnings) == 2


async def test_gap_from_source_reported_not_filled() -> None:
    source = FakeSource(_symbols(), NOW)  # type: ignore[arg-type]
    source.add("BTCUSDT", "1h", series(T0, 10))
    source.missing = {T0 + 3 * HOUR, T0 + 4 * HOUR}
    svc = _service(source)
    report = await svc.download("BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    assert report.gaps == [(T0 + 3 * HOUR, T0 + 5 * HOUR)]
    assert report.downloaded == 8
    loaded = svc.load("BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    assert loaded.gaps == [(T0 + 3 * HOUR, T0 + 5 * HOUR)]


async def test_empty_range_after_cap_is_noop() -> None:
    source = FakeSource(_symbols(), NOW)  # type: ignore[arg-type]
    svc = _service(source)
    report = await svc.download("BTCUSDT", "1h", NOW, NOW + 5 * HOUR)
    assert report.downloaded == 0 and report.gaps == [] and source.fetch_calls == []


async def test_end_capped_at_current_unclosed_candle() -> None:
    source = FakeSource(_symbols(), NOW + 30 * 60_000)  # type: ignore[arg-type]  # 30 min into candle
    source.add("BTCUSDT", "1h", series(T0, 200))
    svc = _service(source, clock_ms=NOW)
    report = await svc.download("BTCUSDT", "1h", T0, NOW + 5 * HOUR)
    assert report.end == NOW
    assert all(c.t < NOW for c in svc.load("BTCUSDT", "1h", T0, NOW + 5 * HOUR).candles)


async def test_symbol_cache_age_boundary_refreshes_at_max_age() -> None:
    source = FakeSource(_symbols(), NOW)  # type: ignore[arg-type]
    store = MemorySymbolStore()
    clock = FakeClock(NOW)
    svc = MarketDataService(source, MemoryCandleStore(), store, clock, 24 * HOUR)
    await svc.symbols()
    assert source.symbol_calls == 1
    clock.now_ms = NOW + 24 * HOUR - 1
    await svc.symbols()
    assert source.symbol_calls == 1
    clock.now_ms = NOW + 24 * HOUR
    await svc.symbols()
    assert source.symbol_calls == 2
    assert store.saved is not None and store.saved[2] == NOW + 24 * HOUR


async def test_unknown_symbol_suggestions_limited_and_no_match_hint() -> None:
    source = FakeSource(_symbols(), NOW)  # type: ignore[arg-type]
    svc = _service(source)
    with pytest.raises(DomainError) as exc:
        await svc.download("ZZZZZZ", "1h", T0, T0 + HOUR)
    assert "ZZZZZZ is not a known symbol" in (exc.value.info.hint or "")


def test_timeframe_table_is_exactly_the_spec() -> None:
    assert TIMEFRAME_MS == {
        "1m": 60_000,
        "5m": 300_000,
        "15m": 900_000,
        "1h": 3_600_000,
        "4h": 14_400_000,
        "1d": 86_400_000,
    }
