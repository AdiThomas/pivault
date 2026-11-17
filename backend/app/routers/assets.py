import base64
import mimetypes
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError

from app import jobs, storage
from app.deps import DB, CurrentUser
from app.models import Asset, AssetKind, AssetStatus, Device, Folder, utcnow
from app.schemas import AssetOut, AssetPage, CheckIn, CheckOut, UploadResult

router = APIRouter(prefix="/api/assets", tags=["assets"])


# ---------- helpers ----------


def _kind_for(mime: str) -> AssetKind:
    if mime.startswith("image/"):
        return AssetKind.photo
    if mime.startswith("video/"):
        return AssetKind.video
    return AssetKind.file


def _encode_cursor(sort_at: datetime, asset_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{sort_at.isoformat()}|{asset_id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        ts, aid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        return datetime.fromisoformat(ts), uuid.UUID(aid)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bad cursor") from exc


async def _owned_asset(db: DB, user_id: uuid.UUID, asset_id: uuid.UUID) -> Asset:
    asset = await db.get(Asset, asset_id)
    if asset is None or asset.owner_id != user_id or asset.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Asset not found")
    return asset


async def _owned_device(db: DB, user_id: uuid.UUID, device_id: uuid.UUID) -> Device:
    device = await db.get(Device, device_id)
    if device is None or device.user_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Device not found")
    return device


# ---------- backup ----------


@router.post("/check", response_model=CheckOut)
async def check_missing(body: CheckIn, user: CurrentUser, db: DB) -> CheckOut:
    """Phone sends local photo IDs; server answers which ones it still needs."""
    device = await _owned_device(db, user.id, body.device_id)
    device.last_seen_at = utcnow()
    have = set(
        await db.scalars(
            select(Asset.device_asset_id).where(
                Asset.device_id == device.id, Asset.device_asset_id.in_(body.device_asset_ids)
            )
        )
    )
    await db.commit()
    return CheckOut(missing=[i for i in body.device_asset_ids if i not in have])


@router.post("", response_model=UploadResult, status_code=status.HTTP_201_CREATED)
async def upload(
    request: Request,
    user: CurrentUser,
    db: DB,
    file: Annotated[UploadFile, File()],
    device_id: Annotated[uuid.UUID | None, Form()] = None,
    device_asset_id: Annotated[str | None, Form(max_length=255)] = None,
    created_at: Annotated[datetime | None, Form()] = None,
    folder_id: Annotated[uuid.UUID | None, Form()] = None,
) -> UploadResult:
    if device_id:
        await _owned_device(db, user.id, device_id)
    if folder_id:
        folder = await db.get(Folder, folder_id)
        if folder is None or folder.owner_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")

    filename = file.filename or "upload"
    mime = file.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if mime == "application/octet-stream":
        mime = mimetypes.guess_type(filename)[0] or mime

    tmp_path, sha256, size = await storage.save_upload_to_temp(file)

    existing = await db.scalar(
        select(Asset).where(Asset.owner_id == user.id, Asset.sha256 == sha256)
    )
    if existing:
        tmp_path.unlink(missing_ok=True)
        if existing.deleted_at is not None:  # re-uploading something in the trash restores it
            existing.deleted_at = None
            await db.commit()
        return UploadResult(asset=AssetOut.model_validate(existing), duplicate=True)

    asset_id = uuid.uuid4()
    when = created_at or datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    rel = storage.commit_original(tmp_path, asset_id, filename, when)
    asset = Asset(
        id=asset_id,
        owner_id=user.id,
        folder_id=folder_id,
        device_id=device_id,
        device_asset_id=device_asset_id,
        kind=_kind_for(mime),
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
        dup = await db.scalar(
            select(Asset).where(
                or_(
                    and_(Asset.owner_id == user.id, Asset.sha256 == sha256),
                    and_(Asset.device_id == device_id, Asset.device_asset_id == device_asset_id),
                )
            )
        )
        if dup is None:
            raise
        return UploadResult(asset=AssetOut.model_validate(dup), duplicate=True)

    if asset.kind is not AssetKind.file:
        await jobs.enqueue_processing(request.app.state.arq, asset.id)
        await db.refresh(asset)
    return UploadResult(asset=AssetOut.model_validate(asset), duplicate=False)


# ---------- browse ----------


@router.get("", response_model=AssetPage)
async def list_assets(
    user: CurrentUser,
    db: DB,
    kind: AssetKind | None = None,
    folder_id: uuid.UUID | None = None,
    root_only: bool = False,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> AssetPage:
    """Default (no filters) = the photo timeline: photos and videos not filed in a folder."""
    q = select(Asset).where(Asset.owner_id == user.id, Asset.deleted_at.is_(None))
    if folder_id:
        q = q.where(Asset.folder_id == folder_id)
    elif kind:
        q = q.where(Asset.kind == kind)
        if root_only:
            q = q.where(Asset.folder_id.is_(None))
    else:
        q = q.where(Asset.kind.in_([AssetKind.photo, AssetKind.video]), Asset.folder_id.is_(None))
    if cursor:
        c_at, c_id = _decode_cursor(cursor)
        q = q.where(or_(Asset.sort_at < c_at, and_(Asset.sort_at == c_at, Asset.id < c_id)))
    q = q.order_by(Asset.sort_at.desc(), Asset.id.desc()).limit(limit + 1)

    rows = list(await db.scalars(q))
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = _encode_cursor(rows[-1].sort_at, rows[-1].id) if has_more else None
    return AssetPage(items=[AssetOut.model_validate(a) for a in rows], next_cursor=next_cursor)


@router.get("/{asset_id}", response_model=AssetOut)
async def get_asset(asset_id: uuid.UUID, user: CurrentUser, db: DB) -> Asset:
    return await _owned_asset(db, user.id, asset_id)


@router.get("/{asset_id}/thumbnail")
async def thumbnail(
    asset_id: uuid.UUID,
    user: CurrentUser,
    db: DB,
    size: Annotated[str, Query(pattern="^(thumb|preview)$")] = "thumb",
) -> FileResponse:
    asset = await _owned_asset(db, user.id, asset_id)
    path = storage.abs_path(storage.thumb_rel(asset.id, size))
    if asset.status is not AssetStatus.ready or not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Thumbnail not ready")
    return FileResponse(
        path,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/{asset_id}/original")
async def original(asset_id: uuid.UUID, user: CurrentUser, db: DB) -> FileResponse:
    """Full file. Starlette's FileResponse honours Range headers, so video seeking works."""
    asset = await _owned_asset(db, user.id, asset_id)
    path = storage.abs_path(asset.storage_path)
    if not path.exists():
        raise HTTPException(status.HTTP_410_GONE, "File missing on disk")
    return FileResponse(
        path, media_type=asset.mime, filename=asset.original_name, content_disposition_type="inline"
    )


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(asset_id: uuid.UUID, user: CurrentUser, db: DB) -> None:
    """Soft delete: the file stays on disk for 30 days (purge job comes in phase 3)."""
    asset = await _owned_asset(db, user.id, asset_id)
    asset.deleted_at = utcnow()
    await db.commit()
