import json
from dataclasses import replace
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
from papertrading.application.market_data import MarketDataService, find_gaps, subtract_ranges
from papertrading.domain.errors import DomainError, ErrorCode
from papertrading.domain.exchange.symbols import SymbolInfo
from papertrading.domain.models import Candle

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "adapters"
    / "fixtures"
    / "binance_exchange_info_sample.json"
)
DAY_MS = 24 * HOUR
Parts = tuple[FakeSource, MemoryCandleStore, MemorySymbolStore, FakeClock, MarketDataService]
T0 = 1_700_000_000_000 - (1_700_000_000_000 % HOUR)
FAR_FUTURE = T0 + 365 * DAY_MS


def _symbols() -> dict[str, SymbolInfo]:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    infos = [parse_symbol_info(item) for item in raw["symbols"]]
    return {info.symbol: info for info in infos}


@pytest.fixture
def parts() -> tuple[
    FakeSource, MemoryCandleStore, MemorySymbolStore, FakeClock, MarketDataService
]:
    source = FakeSource(_symbols(), now_ms=FAR_FUTURE)
    store = MemoryCandleStore()
    symbols = MemorySymbolStore()
    clock = FakeClock(FAR_FUTURE)
    service = MarketDataService(source, store, symbols, clock)
    source.add("BTCUSDT", "1h", series(T0, 10))
    return source, store, symbols, clock, service


async def test_download_stores_candles(parts: Parts) -> None:
    _source, store, _, _, service = parts
    report = await service.download("BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    assert report.downloaded == 10
    assert report.already_stored == 0
    assert report.gaps == []
    assert len(store.read("binance", "BTCUSDT", "1h", T0, T0 + 10 * HOUR)) == 10


async def test_second_download_of_same_range_fetches_nothing(parts: Parts) -> None:
    source, _, _, _, service = parts
    await service.download("BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    calls = len(source.fetch_calls)
    report = await service.download("BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    assert len(source.fetch_calls) == calls
    assert report.downloaded == 0
    assert report.already_stored == 10


async def test_overlapping_range_downloads_only_missing_part(parts: Parts) -> None:
    source, _, _, _, service = parts
    await service.download("BTCUSDT", "1h", T0, T0 + 4 * HOUR)
    source.fetch_calls.clear()
    report = await service.download("BTCUSDT", "1h", T0 + 2 * HOUR, T0 + 8 * HOUR)
    assert source.fetch_calls == [("BTCUSDT", "1h", T0 + 4 * HOUR, T0 + 8 * HOUR)]
    assert report.downloaded == 4
    assert report.already_stored == 2


async def test_current_unclosed_candle_is_never_stored(parts: Parts) -> None:
    source, store, _, _, service = parts
    now = T0 + 5 * HOUR + HOUR // 2
    source.now_ms = now
    source.add("BTCUSDT", "1h", series(T0, 8))
    report = await service.download("BTCUSDT", "1h", T0, T0 + 8 * HOUR)
    assert report.end == T0 + 5 * HOUR
    stored = store.read("binance", "BTCUSDT", "1h", T0, T0 + 8 * HOUR)
    assert max(c.t for c in stored) == T0 + 4 * HOUR


async def test_start_and_end_round_down_to_timeframe(parts: Parts) -> None:
    _, _, _, _, service = parts
    report = await service.download("BTCUSDT", "1h", T0 + HOUR // 2, T0 + 3 * HOUR + HOUR // 2)
    assert (report.start, report.end) == (T0, T0 + 3 * HOUR)
    assert report.downloaded == 3


async def test_gaps_from_source_are_reported_not_filled(parts: Parts) -> None:
    source, store, _, _, service = parts
    source.missing = {T0 + 3 * HOUR, T0 + 4 * HOUR}
    report = await service.download("BTCUSDT", "1h", T0, T0 + 6 * HOUR)
    assert report.gaps == [(T0 + 3 * HOUR, T0 + 5 * HOUR)]
    assert len(store.read("binance", "BTCUSDT", "1h", T0, T0 + 6 * HOUR)) == 4


async def test_bad_candles_are_dropped_and_reported(parts: Parts) -> None:
    source, store, _, _, service = parts
    good = series(T0, 4)
    bad_low_high = replace(candle(T0 + 4 * HOUR), h=90.0)
    unaligned = candle(T0 + 5 * HOUR + 1)
    duplicate = candle(T0 + 2 * HOUR, price=999.0)
    negative_volume = candle(T0 + 6 * HOUR, volume=-1.0)
    source.add("BTCUSDT", "1h", [*good, bad_low_high, unaligned, duplicate, negative_volume])
    report = await service.download("BTCUSDT", "1h", T0, T0 + 7 * HOUR)
    assert report.downloaded == 4
    stored = store.read("binance", "BTCUSDT", "1h", T0, T0 + 7 * HOUR)
    assert [c.t for c in stored] == [T0, T0 + HOUR, T0 + 2 * HOUR, T0 + 3 * HOUR]
    assert any("high below" in w and "1 candle" in w for w in report.warnings)
    assert any("not aligned" in w for w in report.warnings)
    assert any("duplicate" in w for w in report.warnings)
    assert any("negative volume" in w for w in report.warnings)


async def test_unknown_symbol_raises_with_suggestions(parts: Parts) -> None:
    _, _, _, _, service = parts
    with pytest.raises(DomainError) as caught:
        await service.download("BTCUSTD", "1h", T0, T0 + HOUR)
    assert caught.value.info.code == ErrorCode.UNKNOWN_SYMBOL
    assert caught.value.info.hint is not None
    assert "BTCUSDT" in caught.value.info.hint


async def test_unknown_timeframe_is_rejected(parts: Parts) -> None:
    _, _, _, _, service = parts
    with pytest.raises(DomainError) as caught:
        await service.download("BTCUSDT", "3m", T0, T0 + HOUR)
    assert caught.value.info.code == "order_shape"


async def test_symbol_cache_used_while_fresh_and_refreshed_when_old(parts: Parts) -> None:
    source, _, symbols_store, clock, service = parts
    await service.symbols()
    await service.symbols()
    assert source.symbol_calls == 1
    clock.now_ms += 23 * HOUR
    await service.symbols()
    assert source.symbol_calls == 1
    clock.now_ms += 2 * HOUR
    await service.symbols()
    assert source.symbol_calls == 2
    assert symbols_store.saved is not None
    assert symbols_store.saved[2] == clock.now_ms


async def test_fees_come_from_the_same_cache(parts: Parts) -> None:
    source, _, _, _, service = parts
    fees = await service.fees()
    assert "BTCUSDT" in fees
    assert source.symbol_calls == 1


async def test_load_returns_fingerprint_gaps_and_never_downloads(parts: Parts) -> None:
    source, _, _, _, service = parts
    await service.download("BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    calls = len(source.fetch_calls)
    first = service.load("BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    second = service.load("BTCUSDT", "1h", T0, T0 + 10 * HOUR)
    assert len(first.candles) == 10
    assert first.fingerprint == second.fingerprint
    assert first.gaps == []
    assert len(source.fetch_calls) == calls


async def test_load_reports_missing_range_as_gap(parts: Parts) -> None:
    _, _, _, _, service = parts
    loaded = service.load("BTCUSDT", "1h", T0, T0 + 2 * HOUR)
    assert loaded.candles == []
    assert loaded.gaps == [(T0, T0 + 2 * HOUR)]


def test_subtract_ranges_returns_holes() -> None:
    assert subtract_ranges(0, 10, [(2, 4), (6, 8)]) == [(0, 2), (4, 6), (8, 10)]
    assert subtract_ranges(0, 10, [(0, 10)]) == []
    assert subtract_ranges(5, 10, [(0, 2)]) == [(5, 10)]


def test_find_gaps_marks_missing_grid_times() -> None:
    times = [T0, T0 + HOUR, T0 + 4 * HOUR]
    assert find_gaps(times, "1h", T0, T0 + 5 * HOUR) == [(T0 + 2 * HOUR, T0 + 4 * HOUR)]


def test_candle_helper_values_are_valid() -> None:
    c: Candle = candle(T0)
    assert c.l <= min(c.o, c.c) and c.h >= max(c.o, c.c)
