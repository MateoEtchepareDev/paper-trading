from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PT_")

    host: str = "127.0.0.1"
    port: int = 8710
    data_dir: Path = Path("./data")
    backtest_max_wait_s: int = 600
    max_live_runs: int = 3
    sandbox_address: str = "unix:/run/pt/sandbox.sock"
    # A sandbox on this host's loopback port; when set it replaces sandbox_address.
    sandbox_port: int | None = None
    # Initial holdout share, used only until the person changes it in the database.
    holdout_pct: float = Field(default=0.0, ge=0.0, lt=100.0)
    # Host names (no port) the app accepts besides localhost, 127.0.0.1 and [::1]. A host listed
    # here (for example host.docker.internal for an n8n container) only reaches /mcp with a
    # session token (F36). PT_ALLOWED_HOSTS takes comma-separated names.
    allowed_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list[str])
    # Spot balances of a new paper account (applied once, when the database is new).
    initial_balances: dict[str, Decimal] = Field(default_factory=lambda: {"USDT": Decimal("10000")})
    # Replace the exchange with the offline test market (no internet), for the web e2e run.
    fake_market: bool = False

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _split_hosts(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value


@cache
def get_settings() -> Settings:
    return Settings()
