"""Fixtures for the REST tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from rest_support import BASE_URL, make_services

from papertrading.main import create_app
from papertrading.services import Services


@pytest.fixture
def services(tmp_path: Path) -> Services:
    return make_services(tmp_path / "db.sqlite")


@pytest.fixture
def api(services: Services) -> Iterator[TestClient]:
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        yield client
