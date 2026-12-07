from decimal import Decimal
from functools import cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PT_")

    host: str = "127.0.0.1"
    port: int = 8710
    data_dir: Path = Path("./data")
    backtest_max_wait_s: int = 600
    max_live_runs: int = 3
    llm_url: str = "http://10.1.1.52:11434"
    llm_model: str = "qwen3.5:27b"
    sandbox_address: str = "unix:/run/pt/sandbox.sock"
    # A sandbox on this host's loopback port; when set it replaces sandbox_address.
    sandbox_port: int | None = None
    # Initial holdout share, used only until the person changes it in the database.
    holdout_pct: float = Field(default=0.0, ge=0.0, lt=100.0)
    # Host names (no port) the app accepts besides localhost, 127.0.0.1 and [::1].
    allowed_hosts: list[str] = Field(default_factory=list[str])
    # Spot balances of a new paper account (applied once, when the database is new).
    initial_balances: dict[str, Decimal] = Field(default_factory=lambda: {"USDT": Decimal("10000")})
    # Replace the exchange with the offline test market (no internet), for the web e2e run.
    fake_market: bool = False


@cache
def get_settings() -> Settings:
    return Settings()
