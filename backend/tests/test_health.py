import pytest
from fastapi.testclient import TestClient

from papertrading import __version__


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "0.1.0"}


def test_version_is_0_1_0() -> None:
    assert __version__ == "0.1.0"


@pytest.mark.network
def test_health_marked_network_is_deselected_by_default(client: TestClient) -> None:
    # Placeholder for the network-marked suite (no network call here).
    # It must be skipped by plain `uv run pytest` and run by `uv run pytest -m network`.
    assert client.get("/health").status_code == 200
