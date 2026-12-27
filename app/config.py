from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TWIGGY_", env_file=ROOT / ".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://twiggy:twiggy@127.0.0.1:5432/twiggy"
    base_url: str = "http://127.0.0.1:8000"
    mcp_url: str = "http://127.0.0.1:8000/mcp"
    allowed_origins: list[str] = ["http://127.0.0.1:8000", "http://localhost:8000"]
    secure_cookies: bool = False
    eval_enabled: bool = False
    simulation_speed: float = Field(default=60, gt=0)
    llm_provider: str = "gemini"
    llm_model: str = "gemini-3.1-flash-lite"
    gemini_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("TWIGGY_GEMINI_API_KEY", "GEMINI_API_KEY")
    )
    input_price: float | None = None
    output_price: float | None = None
    price_source: str | None = None
    dataset_file: Path = ROOT / "data" / "twiggy_genie_v1.zip"


@lru_cache
def settings() -> Settings:
    return Settings()
