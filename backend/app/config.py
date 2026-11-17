from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (or a .env file)."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="PIVAULT_", extra="ignore")

    database_url: str = "postgresql+asyncpg://pivault:pivault@postgres:5432/pivault"
    redis_url: str = "redis://redis:6379/0"
    storage_root: Path = Path("/data")

    jwt_secret: str = "change-me"
    access_token_minutes: int = 15
    refresh_token_days: int = 30

    admin_email: str | None = None
    admin_password: str | None = None

    max_upload_bytes: int = 10 * 1024**3  # 10 GB
    # Run thumbnailing inside the API process instead of the worker (handy for dev and tests).
    process_inline: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
