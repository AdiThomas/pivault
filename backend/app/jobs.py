"""Post-upload processing: runs in the ARQ worker, or inline when PIVAULT_PROCESS_INLINE=true."""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import media, storage
from app.config import get_settings
from app.db import SessionLocal
from app.models import Asset, AssetKind, AssetStatus, Upload, utcnow

log = logging.getLogger(__name__)


def _process_sync(kind: AssetKind, src_rel: str, asset_id: uuid.UUID) -> media.MediaInfo:
    src = storage.abs_path(src_rel)
    outputs = {size: storage.abs_path(storage.thumb_rel(asset_id, size)) for size in media.SIZES}
    if kind is AssetKind.photo:
        info = media.image_info(src)
        media.make_image_thumbs(src, outputs)
    elif kind is AssetKind.video:
        info = media.video_info(src)
        media.make_video_thumbs(src, outputs, info.duration_s)
    else:
        info = media.MediaInfo()
    return info


async def process_asset(asset_id: uuid.UUID) -> None:
    async with SessionLocal() as db:
        asset = await db.get(Asset, asset_id)
        if asset is None:
            return
        try:
            info = await asyncio.to_thread(_process_sync, asset.kind, asset.storage_path, asset.id)
        except Exception:
            log.exception("processing failed for asset %s", asset_id)
            asset.status = AssetStatus.failed
        else:
            asset.width, asset.height = info.width, info.height
            asset.duration_s, asset.lat, asset.lon = info.duration_s, info.lat, info.lon
            if info.taken_at:
                asset.taken_at = info.taken_at
                asset.sort_at = info.taken_at
            asset.status = AssetStatus.ready
        await db.commit()


async def enqueue_processing(arq_pool: Any, asset_id: uuid.UUID) -> None:
    if arq_pool is None:
        await process_asset(asset_id)
    else:
        await arq_pool.enqueue_job("process_asset_job", str(asset_id))


# ---------- deletion and housekeeping ----------


async def purge_assets(db: AsyncSession, assets: list[Asset]) -> None:
    """Permanently remove assets: rows first, files second.

    If the process dies in between we leak a file on disk, which is harmless; the other
    order could leave a row pointing at a file that no longer exists.
    """
    if not assets:
        return
    targets = [(a.id, a.storage_path) for a in assets]
    ids = [asset_id for asset_id, _ in targets]
    # Finished-upload tombstones point at these assets. Postgres cascades the foreign key, but
    # SQLite (tests, dev) does not enforce it, so remove them explicitly.
    await db.execute(delete(Upload).where(Upload.asset_id.in_(ids)))
    await db.execute(delete(Asset).where(Asset.id.in_(ids)))
    await db.commit()
    for asset_id, storage_path in targets:
        try:
            storage.delete_asset_files(asset_id, storage_path)
        except OSError:
            log.exception("could not remove files of purged asset %s", asset_id)


async def purge_expired_trash(now: datetime | None = None, batch: int = 200) -> int:
    """Delete for good everything that has sat in the trash past the retention period."""
    cutoff = (now or utcnow()) - timedelta(days=get_settings().trash_retention_days)
    purged = 0
    async with SessionLocal() as db:
        while True:
            rows = list(
                await db.scalars(
                    select(Asset)
                    .where(Asset.deleted_at.is_not(None), Asset.deleted_at < cutoff)
                    .limit(batch)
                )
            )
            if not rows:
                break
            await purge_assets(db, rows)
            purged += len(rows)
    if purged:
        log.info("purged %d expired trash items", purged)
    return purged


async def purge_stale_uploads(now: datetime | None = None) -> int:
    """Drop resumable uploads nobody has touched for a day (rows and partial files), and the
    tombstones of finished uploads once they are older than upload_tombstone_hours."""
    s = get_settings()
    now = now or utcnow()
    idle_cutoff = now - timedelta(hours=s.upload_idle_hours)
    tombstone_cutoff = now - timedelta(hours=s.upload_tombstone_hours)
    async with SessionLocal() as db:
        ids = list(
            await db.scalars(
                select(Upload.id).where(
                    or_(
                        and_(Upload.asset_id.is_(None), Upload.updated_at < idle_cutoff),
                        and_(Upload.asset_id.is_not(None), Upload.updated_at < tombstone_cutoff),
                    )
                )
            )
        )
        if ids:
            await db.execute(delete(Upload).where(Upload.id.in_(ids)))
            await db.commit()
    for upload_id in ids:
        try:
            storage.tus_path(upload_id).unlink(missing_ok=True)
        except OSError:
            log.exception("could not remove stale upload %s", upload_id)
    if ids:
        log.info("removed %d stale uploads", len(ids))
    return len(ids)
