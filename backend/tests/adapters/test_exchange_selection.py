"""The market source: the real exchange by default; the offline market only when PT_FAKE_MARKET
is on, and then with a startup warning."""

import logging

import pytest

from papertrading.adapters.outbound.market_data.ccxt_source import CcxtBinanceSource
from papertrading.adapters.outbound.market_data.fake_market import FakeMarket
from papertrading.config import Settings
from papertrading.main import _exchange


def test_the_default_settings_use_the_real_exchange(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PT_FAKE_MARKET", raising=False)
    settings = Settings()
    assert settings.fake_market is False
    source, _, _ = _exchange(settings, lambda: 0)
    assert isinstance(source, CcxtBinanceSource)


def test_the_offline_market_is_used_only_when_asked_and_logs_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PT_FAKE_MARKET", "1")
    caplog.set_level(logging.WARNING)
    source, _, _ = _exchange(Settings(), lambda: 0)
    assert isinstance(source, FakeMarket)
    assert "PT_FAKE_MARKET is on" in caplog.text
