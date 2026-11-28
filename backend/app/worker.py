"""ARQ worker entrypoint: `arq app.worker.WorkerSettings`."""

import uuid
from typing import Any

from arq import cron
from arq.connections import RedisSettings

from app.config import get_settings
from app.jobs import process_asset, purge_expired_trash, purge_stale_uploads


async def process_asset_job(ctx: dict[str, Any], asset_id: str) -> None:
    await process_asset(uuid.UUID(asset_id))


async def purge_trash_job(ctx: dict[str, Any]) -> int:
    return await purge_expired_trash()


async def purge_uploads_job(ctx: dict[str, Any]) -> int:
    return await purge_stale_uploads()


class WorkerSettings:
    functions = [process_asset_job]
    cron_jobs = [
        # Daily, at a quiet hour: empty trash older than the retention period (30 days).
        cron(purge_trash_job, hour=3, minute=30),
        # Hourly: resumable uploads idle for more than 24 hours.
        cron(purge_uploads_job, minute=17),
    ]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 2  # the Pi has 4 cores; leave room for the API and Postgres
    job_timeout = 600
