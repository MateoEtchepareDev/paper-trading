"""F26 B2 surfaces: /api/bots previews a Futures Grid with its margin and levels, and refuses a
start when live trading is off, as for the other bots. The numbers are the hand values of
test_f26_b2_grid: levels 100, 150, 200 and 600 of margin per level at 1x."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.main import create_app
from papertrading.services import Services

GRID_PARAMS = {
    "investment": 1800,
    "leverage": 1,
    "lower_price": 100,
    "upper_price": 200,
    "grids": 2,
    "direction": "neutral",
}


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[tuple[TestClient, Services]]:
    services = make_services(tmp_path / "db.sqlite")
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client, services


def test_b2_rest_preview_of_a_futures_grid_gives_levels_and_margin(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    response = client.post(
        "/api/bots/preview",
        json={
            "bot": "futures_grid",
            "symbol": "BTCUSDT",
            "params": GRID_PARAMS,
            "reference_price": "140",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["levels"] == ["100", "150", "200"]
    assert body["margin_per_level"] == "600"
    assert body["notional_per_level"] == "600"
    assert body["profit_per_grid_gross"] == "200"
    assert body["profit_per_grid_net"] == "199"
    assert body["initial_position"] == "0"
    assert body["warnings"] == []


def test_b2_rest_preview_warns_outside_the_range(rig: tuple[TestClient, Services]) -> None:
    client, _ = rig
    response = client.post(
        "/api/bots/preview",
        json={
            "bot": "futures_grid",
            "symbol": "BTCUSDT",
            "params": GRID_PARAMS,
            "reference_price": "210",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == [
        "the price is outside the range: nothing is placed until it returns"
    ]


def test_b2_rest_refuses_a_futures_grid_with_a_stop_price_on_the_wrong_side(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    response = client.post(
        "/api/bots/preview",
        json={
            "bot": "futures_grid",
            "symbol": "BTCUSDT",
            "params": {**GRID_PARAMS, "upper_stop_price": 150},
        },
    )
    assert response.status_code >= 400
    assert "upper_stop_price" in response.text


def test_b2_rest_start_of_a_futures_grid_needs_live_trading(
    rig: tuple[TestClient, Services],
) -> None:
    client, _ = rig
    response = client.post(
        "/api/bots/start",
        json={
            "bot": "futures_grid",
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "params": GRID_PARAMS,
        },
    )
    assert response.status_code >= 400
    assert "live_unavailable" in response.text
