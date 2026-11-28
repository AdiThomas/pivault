from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (or a .env file)."""

    # env_ignore_empty: docker-compose.yml passes every setting as ${PIVAULT_X:-}, so one left
    # out of deploy/.env arrives as "" and must fall back to the default below.
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="PIVAULT_", extra="ignore", env_ignore_empty=True
    )

    database_url: str = "postgresql+asyncpg://pivault:pivault@postgres:5432/pivault"
    redis_url: str = "redis://redis:6379/0"
    storage_root: Path = Path("/data")

    jwt_secret: str = "change-me"
    access_token_minutes: int = 15
    refresh_token_days: int = 30

    admin_email: str | None = None
    admin_password: str | None = None

    max_upload_bytes: int = 10 * 1024**3  # 10 GB
    # Uploads are refused (HTTP 507) when they would leave less than this free on storage_root.
    # Until the SSDs arrive the SD card also holds the OS and Postgres: a full card stops both.
    min_free_bytes: int = 10 * 1024**3  # 10 GiB
    # Run thumbnailing inside the API process instead of the worker (handy for dev and tests).
    process_inline: bool = False
    # Production schema changes go through Alembic (see entrypoint.sh). Tests and the dev
    # compose set this to true to get tables straight from the models instead.
    auto_create_tables: bool = False
    # The web refresh cookie is marked Secure. Turn off only for plain-http dev and tests.
    cookie_secure: bool = True
    trash_retention_days: int = 30
    upload_idle_hours: int = 24
    # How long a finished tus upload still answers HEAD/PATCH with its Upload-Asset-Id, so a
    # client that lost the final response can recover the asset id instead of re-uploading.
    upload_tombstone_hours: int = 24

    # Host control agent (pi-agent/), reached over a Unix socket mounted into the container.
    agent_socket: str = "/run/pivault-agent/agent.sock"
    # Use canned in-process data instead of the socket (tests and PC development).
    agent_fake: bool = False
    agent_timeout_seconds: float = 10.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
