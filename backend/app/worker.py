"""ARQ worker entrypoint: `arq app.worker.WorkerSettings`."""

import uuid

from arq.connections import RedisSettings

from app.config import get_settings
from app.jobs import process_asset


async def process_asset_job(ctx, asset_id: str) -> None:
    await process_asset(uuid.UUID(asset_id))


class WorkerSettings:
    functions = [process_asset_job]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 2  # the Pi has 4 cores; leave room for the API and Postgres
    job_timeout = 600
