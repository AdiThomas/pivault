"""The one path every finished upload takes (multipart and tus): dedup, move, record, process."""

import mimetypes
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import jobs, metrics, storage
from app.models import Asset, AssetKind, AssetStatus, Device, Folder

OCTET = "application/octet-stream"


def kind_for(mime: str) -> AssetKind:
    if mime.startswith("image/"):
        return AssetKind.photo
    if mime.startswith("video/"):
        return AssetKind.video
    return AssetKind.file


def resolve_mime(filename: str, declared: str | None) -> str:
    mime = (declared or "").strip().lower()
    # Only accept something shaped like type/subtype; anything else falls back to a guess.
    if not mime or mime == OCTET or "/" not in mime or len(mime) > 127 or not mime.isprintable():
        mime = mimetypes.guess_type(filename)[0] or OCTET
    return mime


async def owned_device(db: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID) -> Device:
    device = await db.get(Device, device_id)
    if device is None or device.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    return device


async def owned_folder(db: AsyncSession, user_id: uuid.UUID, folder_id: uuid.UUID) -> Folder:
    folder = await db.get(Folder, folder_id)
    if folder is None or folder.owner_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")
    return folder


async def _adopt_device_ids(
    db: AsyncSession, asset: Asset, device_id: uuid.UUID | None, device_asset_id: str | None
) -> None:
    """Record the phone's ids on a deduplicated asset that has none yet.

    After a reinstall (or for photos first uploaded from the web or Files) the server holds
    the bytes but not the phone's local id, so /assets/check would keep asking for them. If
    that (device, local id) pair already names another asset, leave everything as it is.
    """
    if asset.device_id is not None or device_id is None or not device_asset_id:
        return
    taken = await db.scalar(
        select(Asset.id).where(
            Asset.device_id == device_id, Asset.device_asset_id == device_asset_id
        )
    )
    if taken is not None:
        return
    asset.device_id, asset.device_asset_id = device_id, device_asset_id
    try:
        await db.commit()
    except IntegrityError:  # a parallel request claimed the pair first
        await db.rollback()
        await db.refresh(asset)


async def ingest_file(
    db: AsyncSession,
    arq_pool: Any,
    *,
    owner_id: uuid.UUID,
    tmp_path: Path,
    sha256: str,
    size: int,
    filename: str,
    declared_mime: str | None,
    device_id: uuid.UUID | None = None,
    device_asset_id: str | None = None,
    created_at: datetime | None = None,
    folder_id: uuid.UUID | None = None,
) -> tuple[Asset, bool]:
    """Turn a fully received temp file into an asset. Returns (asset, duplicate).

    The caller has already checked that device_id and folder_id belong to the owner. The temp
    file is always consumed: moved into originals/ or deleted when it is a duplicate.
    `filename` is only ever stored in the database; the path on disk comes from the asset id.
    """
    filename = filename or "upload"
    mime = resolve_mime(filename, declared_mime)

    existing = await db.scalar(
        select(Asset).where(Asset.owner_id == owner_id, Asset.sha256 == sha256)
    )
    if existing:
        tmp_path.unlink(missing_ok=True)
        if existing.deleted_at is not None:  # re-uploading something in the trash restores it
            existing.deleted_at = None
            await db.commit()
        await _adopt_device_ids(db, existing, device_id, device_asset_id)
        metrics.DEDUP_HITS.inc()
        return existing, True

    asset_id = uuid.uuid4()
    when = created_at or datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    rel = storage.commit_original(tmp_path, asset_id, filename, when)
    asset = Asset(
        id=asset_id,
        owner_id=owner_id,
        folder_id=folder_id,
        device_id=device_id,
        device_asset_id=device_asset_id,
        kind=kind_for(mime),
        status=AssetStatus.processing,
        original_name=filename[:255],
        mime=mime,
        size_bytes=size,
        sha256=sha256,
        storage_path=rel,
        sort_at=when,
    )
    if asset.kind is AssetKind.file:
        asset.status = AssetStatus.ready
    db.add(asset)
    try:
        await db.commit()
    except IntegrityError:
        # Lost a race with a parallel upload of the same file, or same phone ID re-sent.
        await db.rollback()
        storage.abs_path(rel).unlink(missing_ok=True)
        clauses = [and_(Asset.owner_id == owner_id, Asset.sha256 == sha256)]
        if device_id is not None and device_asset_id is not None:
            clauses.append(
                and_(Asset.device_id == device_id, Asset.device_asset_id == device_asset_id)
            )
        dup = await db.scalar(select(Asset).where(or_(*clauses)))
        if dup is None:
            raise
        metrics.DEDUP_HITS.inc()
        return dup, True

    metrics.UPLOADS.inc()
    metrics.UPLOAD_BYTES.inc(size)
    if asset.kind is not AssetKind.file:
        await jobs.enqueue_processing(arq_pool, asset.id)
        await db.refresh(asset)
    return asset, False
