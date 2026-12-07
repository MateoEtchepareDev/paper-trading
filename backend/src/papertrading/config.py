from functools import cache
from pathlib import Path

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


@cache
def get_settings() -> Settings:
    return Settings()
