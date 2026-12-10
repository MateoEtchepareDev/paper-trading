"""F21 surfaces: /api/bots lists the bots and refuses bad settings with field errors.

The preview runs through the same service the MCP tools use. No network: the fake market knows
BTCUSDT."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rest_support import (
    BASE_URL,
    COIN_HOUR,
    COIN_RAW,
    COIN_T0,
    coin_services,
    make_services,
)

from papertrading.application.bots import BotService
from papertrading.main import create_app
from papertrading.services import Services


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[tuple[TestClient, Services]]:
    services = make_services(tmp_path / "db.sqlite")
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client, services


def test_ac1_rest_lists_the_three_bots_with_their_binance_settings(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    body = client.get("/api/bots").json()
    assert [bot["bot"] for bot in body["bots"]] == [
        "grid",
        "dca",
        "rebalance",
        "futures_grid",
        "funding_arb",
    ]
    assert [bot["reserved_name"] for bot in body["bots"]] == [
        "bot.grid",
        "bot.dca",
        "bot.rebalance",
        "bot.futures_grid",
        "bot.funding_arb",
    ]
    grid = next(bot for bot in body["bots"] if bot["bot"] == "grid")
    grids = next(row for row in grid["parameters"] if row["name"] == "grids")
    assert (grids["minimum"], grids["maximum"], grids["default"]) == ("2", "150", 10)


def test_ac1_rest_preview_refuses_bad_settings_with_field_errors(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    response = client.post(
        "/api/bots/preview",
        json={
            "bot": "grid",
            "symbol": "BTCUSDT",
            "params": {"investment": 300, "lower_price": 90, "upper_price": 110, "grids": 151},
        },
    )
    assert response.status_code >= 400
    assert "bot_params" in response.text
    assert "grids" in response.text


async def test_ac1_preview_levels_come_from_the_service(tmp_path: Path) -> None:
    # Arithmetic 90..110 with 4 grids: 90, 95, 100, 105, 110 at reference 100.
    services = make_services(tmp_path / "db.sqlite")
    service = BotService(services.strategies, services.backtests, None, services.market)
    result = await service.preview(
        "grid",
        {"investment": 400, "lower_price": 90, "upper_price": 110, "grids": 4},
        "BTCUSDT",
        Decimal(100),
    )
    assert result["levels"] == ["90", "95", "100", "105", "110"]
    assert result["quote_per_grid"] == "100"
    assert result["warnings"] == []


async def test_ac1_preview_outside_the_range_warns(tmp_path: Path) -> None:
    services = make_services(tmp_path / "db.sqlite")
    service = BotService(services.strategies, services.backtests, None, services.market)
    result = await service.preview(
        "grid",
        {"investment": 400, "lower_price": 90, "upper_price": 110, "grids": 4},
        "BTCUSDT",
        Decimal(120),
    )
    assert result["warnings"] == [
        "the price is outside the range: nothing is placed until it returns"
    ]


def test_ac1_rest_rebalance_preview_with_prices_gives_the_initial_orders(tmp_path: Path) -> None:
    with TestClient(create_app(coin_services(tmp_path / "db.sqlite")), base_url=BASE_URL) as client:
        response = client.post(
            "/api/bots/preview",
            json={
                "bot": "rebalance",
                "params": COIN_RAW,
                "prices": {"BTCUSDT": "20000", "ETHUSDT": "1000", "BNBUSDT": "300"},
            },
        )
    assert response.status_code == 200, response.text
    assert [(o["symbol"], o["side"], o["quantity"]) for o in response.json()["orders"]] == [
        ("BTCUSDT", "BUY", "0.025"),
        ("ETHUSDT", "BUY", "0.3"),
        ("BNBUSDT", "BUY", "0.633"),
    ]


def test_ac1_rest_rebalance_backtest_is_a_saved_run_listed_by_runs(tmp_path: Path) -> None:
    with TestClient(create_app(coin_services(tmp_path / "db.sqlite")), base_url=BASE_URL) as client:
        response = client.post(
            "/api/bots/backtest",
            json={
                "bot": "rebalance",
                "params": COIN_RAW,
                "start": COIN_T0,
                "end": COIN_T0 + 40 * COIN_HOUR,
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["run_id"].startswith("r-")
        assert body["status"] == "done"
        assert body["symbol"] == "BTCUSDT,ETHUSDT,BNBUSDT"
        assert body["bot_numbers"]["rebalances"] >= 1
        listed = client.get("/api/runs").json()
        assert [row["run_id"] for row in listed["runs"]] == [body["run_id"]]


def test_ac1_rest_rebalance_start_needs_live_trading(tmp_path: Path) -> None:
    with TestClient(create_app(coin_services(tmp_path / "db.sqlite")), base_url=BASE_URL) as client:
        response = client.post("/api/bots/start", json={"bot": "rebalance", "params": COIN_RAW})
    assert response.status_code >= 400
    assert "live_unavailable" in response.text
