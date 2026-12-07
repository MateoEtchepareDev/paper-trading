"""F20 REST: the stored candles route for the charts (AC1).

It returns stored candles only, resamples above 20,000 candles with a flag, never returns holdout
candles while the holdout is active, and gives clear errors for missing data.
"""

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from application.test_run_backtest import SIM, WARM, wave_candles
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.application.candle_view import MAX_CANDLES, resample, serve_timeframe
from papertrading.domain.errors import DomainError
from papertrading.domain.models import Candle
from papertrading.main import create_app

HOUR = 3_600_000
DAY = 24 * HOUR


def _client(tmp_path: Path, holdout_pct: float = 0.0) -> TestClient:
    services = make_services(tmp_path / "db.sqlite", holdout_pct=holdout_pct)
    candles = wave_candles(WARM + SIM)
    asyncio.run(services.market.download("BTCUSDT", "1h", candles[0].t, candles[-1].t + HOUR))
    return TestClient(create_app(services), base_url=BASE_URL)


def _stored(client: TestClient) -> tuple[int, int]:
    services = client.app.state.api.services  # type: ignore[attr-defined]
    stored = services.market.stored_range("BTCUSDT", "1h")
    assert stored is not None
    return stored


def test_candles_come_from_the_store_as_decimal_strings(tmp_path: Path) -> None:
    client = _client(tmp_path)
    first, last = _stored(client)
    body = client.get(
        "/api/data/candles",
        params={
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": str(first),
            "end": str(last + HOUR),
        },
    ).json()
    assert body["timeframe"] == "1h"
    assert body["resampled_from"] is None
    assert body["holdout_cutoff"] is None
    assert body["count"] == len(body["candles"]) == (last - first) // HOUR + 1
    row = body["candles"][0]
    assert row["time"] == first
    assert all(isinstance(row[key], str) for key in ("open", "high", "low", "close", "volume"))


def test_holdout_candles_are_never_returned(tmp_path: Path) -> None:
    client = _client(tmp_path, holdout_pct=20.0)
    first, last = _stored(client)
    body = client.get(
        "/api/data/candles",
        params={
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": str(first),
            "end": str(last + DAY),
        },
    ).json()
    cutoff = body["holdout_cutoff"]
    assert cutoff is not None and first < cutoff <= last
    assert body["end"] == cutoff
    assert body["candles"]
    assert max(row["time"] for row in body["candles"]) < cutoff
    assert cutoff == client.app.state.api.guard.cutoff_for("BTCUSDT", "1h")  # type: ignore[attr-defined]


def test_a_range_entirely_in_the_holdout_is_empty_with_the_cutoff(tmp_path: Path) -> None:
    client = _client(tmp_path, holdout_pct=20.0)
    _, last = _stored(client)
    body = client.get(
        "/api/data/candles",
        params={"symbol": "BTCUSDT", "timeframe": "1h", "start": str(last), "end": str(last + DAY)},
    ).json()
    assert body["count"] == 0
    assert body["holdout_cutoff"] is not None and body["holdout_cutoff"] < last


def test_a_range_above_the_limit_is_resampled_and_flagged(tmp_path: Path) -> None:
    client = _client(tmp_path)
    first, _ = _stored(client)
    days = MAX_CANDLES // 24 + 100
    body = client.get(
        "/api/data/candles",
        params={
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": str(first),
            "end": str(first + days * DAY),
        },
    ).json()
    assert body["requested_timeframe"] == "1h"
    assert body["timeframe"] == "4h"
    assert body["resampled_from"] == "1h"
    assert body["count"] <= MAX_CANDLES


def test_missing_data_and_bad_input_give_codes_with_hints(tmp_path: Path) -> None:
    client = _client(tmp_path)
    first, _ = _stored(client)
    missing = client.get(
        "/api/data/candles",
        params={
            "symbol": "BTCUSDT",
            "timeframe": "5m",
            "start": str(first),
            "end": str(first + HOUR),
        },
    )
    assert missing.status_code == 409
    assert missing.json()["error"]["code"] == "no_data"
    assert "download_data" in missing.json()["error"]["hint"]

    unknown = client.get(
        "/api/data/candles",
        params={
            "symbol": "BTCUSD",
            "timeframe": "1h",
            "start": str(first),
            "end": str(first + HOUR),
        },
    )
    assert unknown.status_code == 400
    assert unknown.json()["error"]["code"] == "unknown_symbol"

    bad_tf = client.get(
        "/api/data/candles",
        params={
            "symbol": "BTCUSDT",
            "timeframe": "2h",
            "start": str(first),
            "end": str(first + HOUR),
        },
    )
    assert bad_tf.status_code == 400

    backwards = client.get(
        "/api/data/candles",
        params={
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "start": str(first + HOUR),
            "end": str(first),
        },
    )
    assert backwards.status_code == 400


def test_serve_timeframe_picks_the_first_larger_one_that_fits() -> None:
    assert serve_timeframe(0, 1000 * 60_000, "1m") == "1m"
    assert serve_timeframe(0, 30 * DAY, "1m") == "5m"
    with pytest.raises(DomainError) as raised:
        serve_timeframe(0, 100_000 * DAY, "1h")
    assert "more than" in (raised.value.info.hint or "")


def test_resample_aggregates_ohlcv_exactly() -> None:
    candles = [
        Candle(t=0, o=1.0, h=5.0, l=0.5, c=2.0, v=1.0),
        Candle(t=HOUR, o=2.0, h=9.0, l=1.5, c=3.0, v=2.0),
        Candle(t=2 * HOUR, o=3.0, h=4.0, l=2.5, c=3.5, v=0.5),
        Candle(t=4 * HOUR, o=3.5, h=3.6, l=3.4, c=3.5, v=1.0),
    ]
    bars = resample(candles, "1h", "4h")
    assert [b.time for b in bars] == [0, 4 * HOUR]
    first = bars[0]
    assert (str(first.open), str(first.high), str(first.low), str(first.close)) == (
        "1.0",
        "9.0",
        "0.5",
        "3.5",
    )
    assert str(first.volume) == "3.5"
    assert str(bars[1].volume) == "1.0"


def _backtest(client: TestClient, params: dict[str, object] | None = None) -> str:
    from decimal import Decimal

    from application.test_run_backtest import END, START

    from papertrading.application.runs import BacktestRequest

    services = client.app.state.api.services  # type: ignore[attr-defined]
    req = BacktestRequest(
        code="builtin:flip_flop",
        symbol="BTCUSDT",
        timeframe="1h",
        start=START,
        end=END,
        params=params or {},
        initial_quote=Decimal("10000"),
    )
    record = asyncio.run(services.backtests.execute(req))
    assert record.metrics is not None
    return record.run_id


def test_report_is_the_full_metrics_of_the_run(tmp_path: Path) -> None:
    from papertrading.application.ports import TIMEFRAME_MS
    from papertrading.domain.metrics.report import MetricsInput, compute_metrics

    client = _client(tmp_path)
    run_id = _backtest(client)
    body = client.get(f"/api/runs/{run_id}/report").json()
    services = client.app.state.api.services  # type: ignore[attr-defined]
    record = asyncio.run(services.registry.find(run_id))
    assert record is not None and record.metrics is not None
    stored = services.market.read_stored("BTCUSDT", "1h", record.request.start, record.request.end)
    info = asyncio.run(services.market.symbol_info("BTCUSDT"))
    expected = compute_metrics(
        MetricsInput(
            equity=[(p.time, float(p.equity)) for p in record.equity_curve],
            candles=[c for c in stored if c.t in {p.time for p in record.equity_curve}],
            fills=record.fills,
            initial_equity=float(record.request.initial_quote),
            periods_per_year=365.0 * 86_400_000 / TIMEFRAME_MS["1h"],
            base_asset=info.base_asset,
            quote_asset=info.quote_asset,
            dust_qty=float(info.lot_size.step_size),
        )
    )
    metrics = body["metrics"]
    assert metrics["sharpe"] == expected.sharpe
    assert metrics["max_drawdown_pct"] == expected.max_drawdown_pct
    assert metrics["trades_all"]["trades"] == expected.trades_all.trades
    assert metrics["trades_long"] == expected.to_dict()["trades_long"]
    assert metrics["monthly_returns"] == expected.to_dict()["monthly_returns"]
    assert body["guard"]["holdout"] == "off"
    assert isinstance(body["notices"], list)


def test_notices_carry_codes_and_values_next_to_the_english_text(tmp_path: Path) -> None:
    client = _client(tmp_path)
    run_id = _backtest(client)
    body = client.get(f"/api/runs/{run_id}").json()
    codes = {notice["code"]: notice for notice in body["notices"]}
    assert "few_round_trips" in codes
    assert codes["few_round_trips"]["values"]["minimum"] == 30
    assert [n["message"] for n in body["notices"]] == body["warnings"]


def test_buy_and_hold_benchmark_follows_the_first_close() -> None:
    from papertrading.application.benchmark import buy_and_hold

    held = buy_and_hold([1, 2, 3], {1: 100.0, 2: 110.0, 3: 90.0}, Decimal("1000"))
    assert [str(value) for _, value in held] == ["1000", "1100", "900"]
    assert buy_and_hold([1, 2], {2: 5.0}, Decimal("1000")) == []


def test_compare_differences_name_the_field_and_each_runs_value(tmp_path: Path) -> None:
    client = _client(tmp_path)
    first = _backtest(client)
    second = _backtest(client, {"fast": 3})
    body = client.get("/api/runs/compare", params={"ids": f"{first},{second}"}).json()
    assert "params" in body["differences"]
    item = next(i for i in body["difference_items"] if i["field"] == "params")
    assert item["values"][first] == "{}"
    assert item["values"][second] == '{"fast": 3}'
