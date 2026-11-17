"""Post-upload processing: runs in the ARQ worker, or inline when PIVAULT_PROCESS_INLINE=true."""

import asyncio
import logging
import uuid

from app import media, storage
from app.db import SessionLocal
from app.models import Asset, AssetKind, AssetStatus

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


async def enqueue_processing(arq_pool, asset_id: uuid.UUID) -> None:
    if arq_pool is None:
        await process_asset(asset_id)
    else:
        await arq_pool.enqueue_job("process_asset_job", str(asset_id))
