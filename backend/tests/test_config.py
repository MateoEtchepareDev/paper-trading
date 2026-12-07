from pathlib import Path

import pytest

from papertrading.config import Settings, get_settings


def test_defaults() -> None:
    settings = Settings()

    assert settings.host == "127.0.0.1"
    assert settings.port == 8710
    assert settings.data_dir == Path("./data")
    assert settings.backtest_max_wait_s == 600
    assert settings.max_live_runs == 3
    assert settings.llm_url == "http://10.1.1.52:11434"
    assert settings.llm_model == "qwen3.5:27b"


def test_port_is_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PT_PORT", "9123")
    monkeypatch.setenv("PT_MAX_LIVE_RUNS", "5")

    settings = Settings()

    assert settings.port == 9123
    assert settings.max_live_runs == 5


def test_get_settings_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PT_PORT", "9124")

    first = get_settings()

    assert get_settings() is first
    assert first.port == 9124


def test_sandbox_address_default_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from papertrading.config import Settings

    assert Settings().sandbox_address == "unix:/run/pt/sandbox.sock"
    monkeypatch.setenv("PT_SANDBOX_ADDRESS", "tcp:127.0.0.1:8711")
    assert Settings().sandbox_address == "tcp:127.0.0.1:8711"
