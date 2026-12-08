"""F32 secrets store (AC1): the key lives in data_dir/secrets.json, is written owner-only where the
OS allows it, can be cleared, and never appears in a view."""

import json
import os
from pathlib import Path

import pytest

from papertrading.adapters.outbound.storage.secrets_store import SecretsStore
from papertrading.application.model_settings import API_KEY_NAME, ModelSettingsService

KEY = "sk-test-SECRET-123"


class _Settings:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str) -> None:
        self.values[key] = value


def test_the_key_is_written_to_secrets_json_and_read_back(tmp_path: Path) -> None:
    store = SecretsStore(tmp_path)
    store.set(API_KEY_NAME, KEY)
    written = json.loads((tmp_path / "secrets.json").read_text(encoding="utf-8"))
    assert written == {API_KEY_NAME: KEY}
    assert SecretsStore(tmp_path).get(API_KEY_NAME) == KEY
    store.set(API_KEY_NAME, None)
    assert store.get(API_KEY_NAME) is None
    assert json.loads((tmp_path / "secrets.json").read_text(encoding="utf-8")) == {}


@pytest.mark.skipif(os.name != "posix", reason="owner-only mode is a POSIX rule")
def test_the_secrets_file_is_owner_only_on_posix(tmp_path: Path) -> None:
    SecretsStore(tmp_path).set(API_KEY_NAME, KEY)
    assert (tmp_path / "secrets.json").stat().st_mode & 0o777 == 0o600


def test_a_view_says_set_and_never_shows_the_key(tmp_path: Path) -> None:
    service = ModelSettingsService(_Settings(), SecretsStore(tmp_path), lambda s, k: None)  # type: ignore[arg-type,return-value]
    service.update(
        {"provider": "anthropic", "base_url": "http://h:1", "model": "m", "api_key": KEY}
    )
    view = service.view()
    assert view["api_key"] == "set" and KEY not in str(view)
    assert view["ready"] is True and view["builtin_ready"] is False
    service.update({"api_key": ""})
    assert service.view()["api_key"] == "none" and service.view()["ready"] is False


def test_a_damaged_secrets_file_is_reported_without_its_contents(tmp_path: Path) -> None:
    (tmp_path / "secrets.json").write_text(f"{{not json {KEY}", encoding="utf-8")
    with pytest.raises(RuntimeError) as exc:
        SecretsStore(tmp_path).get(API_KEY_NAME)
    assert KEY not in str(exc.value)
