import base64
import uuid
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import jobs, storage
from app.deps import DB, CurrentUser
from app.ingest import ingest_file, owned_device, owned_folder
from app.models import Asset, AssetKind, AssetStatus, utcnow
from app.schemas import (
    AssetOut,
    AssetPage,
    AssetPatch,
    BulkFailure,
    BulkIn,
    BulkOut,
    CheckIn,
    CheckOut,
    MapPoint,
    UploadResult,
    YearGroup,
)

router = APIRouter(prefix="/api/assets", tags=["assets"])
UPLOAD_PATH = "/api/assets"


class UploadSpaceGuardMiddleware:
    """Free-space guard for plain multipart uploads (POST /api/assets).

    FastAPI parses the whole multipart body before the route runs, so the route itself is too
    late to refuse a file the disk cannot take. This sits in front: it answers 507 straight
    away when Content-Length says the body will not fit, and while the body streams in it
    re-checks free space every few MiB and aborts with 507 once it drops below the reserve.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or scope["path"].rstrip("/") != UPLOAD_PATH
        ):
            await self.app(scope, receive, send)
            return
        length = Headers(scope=scope).get("content-length", "")
        if length.isascii() and length.isdigit():
            try:
                storage.ensure_space(int(length))
            except HTTPException as exc:
                response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
                await response(scope, receive, send)
                return

        received = 0

        async def guarded_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received >= storage.SPACE_CHECK_EVERY:
                    received = 0
                    # FastAPI re-raises an HTTPException from body parsing as is: a clean 507.
                    storage.ensure_space(0)
            return message

        await self.app(scope, guarded_receive, send)


trash_router = APIRouter(prefix="/api/trash", tags=["trash"])
search_router = APIRouter(prefix="/api/search", tags=["search"])

MAP_CAP = 5000
ON_THIS_DAY_CAP = 500


# ---------- helpers ----------


def _encode_cursor(sort_at: datetime, asset_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{sort_at.isoformat()}|{asset_id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        ts, aid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        return datetime.fromisoformat(ts), uuid.UUID(aid)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bad cursor") from exc


async def _page(
    db: DB,
    conditions: list[ColumnElement[bool]],
    order_col: InstrumentedAttribute[datetime] | InstrumentedAttribute[datetime | None],
    cursor: str | None,
    limit: int,
) -> AssetPage:
    """Keyset pagination, newest first, on (order_col, id)."""
    q = select(Asset).where(*conditions)
    if cursor:
        c_at, c_id = _decode_cursor(cursor)
        q = q.where(or_(order_col < c_at, and_(order_col == c_at, Asset.id < c_id)))
    rows = list(await db.scalars(q.order_by(order_col.desc(), Asset.id.desc()).limit(limit + 1)))
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if has_more:
        last = rows[-1]
        key = last.deleted_at if order_col is Asset.deleted_at else last.sort_at
        assert key is not None
        next_cursor = _encode_cursor(key, last.id)
    return AssetPage(items=[AssetOut.model_validate(a) for a in rows], next_cursor=next_cursor)


async def _owned_asset(
    db: DB, user_id: uuid.UUID, asset_id: uuid.UUID, *, include_trashed: bool = False
) -> Asset:
    asset = await db.get(Asset, asset_id)
    if (
        asset is None
        or asset.owner_id != user_id
        or (asset.deleted_at is not None and not include_trashed)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Asset not found")
    return asset


def _to_utc(value: datetime) -> datetime:
    """Naive input is taken as UTC. SQLite compares stored UTC wall time, so always convert."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _bbox_conditions(bbox: str) -> list[ColumnElement[bool]]:
    """Parse "minLon,minLat,maxLon,maxLat". minLon > maxLon means the box crosses 180°."""
    try:
        min_lon, min_lat, max_lon, max_lat = (float(part) for part in bbox.split(","))
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "bbox must be minLon,minLat,maxLon,maxLat"
        ) from exc
    ok = (
        -180 <= min_lon <= 180
        and -180 <= max_lon <= 180
        and -90 <= min_lat <= max_lat <= 90  # also rejects NaN
    )
    if not ok:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bbox out of range")
    lon_ok = (
        and_(Asset.lon >= min_lon, Asset.lon <= max_lon)
        if min_lon <= max_lon
        else or_(Asset.lon >= min_lon, Asset.lon <= max_lon)
    )
    return [Asset.lat.is_not(None), Asset.lat >= min_lat, Asset.lat <= max_lat, lon_ok]


# ---------- backup ----------


@router.post("/check", response_model=CheckOut)
async def check_missing(body: CheckIn, user: CurrentUser, db: DB) -> CheckOut:
    """Phone sends local photo IDs; server answers which ones it still needs."""
    device = await owned_device(db, user.id, body.device_id)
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
        await owned_device(db, user.id, device_id)
    if folder_id:
        await owned_folder(db, user.id, folder_id)

    tmp_path, sha256, size = await storage.save_upload_to_temp(file)
    asset, duplicate = await ingest_file(
        db,
        request.app.state.arq,
        owner_id=user.id,
        tmp_path=tmp_path,
        sha256=sha256,
        size=size,
        filename=file.filename or "upload",
        declared_mime=file.content_type,
        device_id=device_id,
        device_asset_id=device_asset_id,
        created_at=created_at,
        folder_id=folder_id,
    )
    return UploadResult(asset=AssetOut.model_validate(asset), duplicate=duplicate)


# ---------- bulk ----------


@router.post("/bulk", response_model=BulkOut)
async def bulk(body: BulkIn, user: CurrentUser, db: DB) -> BulkOut:
    """Apply one action to many assets. Each id succeeds or fails on its own."""
    if body.action == "move" and body.folder_id is not None:
        await owned_folder(db, user.id, body.folder_id)
    ids = list(dict.fromkeys(body.ids))  # drop repeats, keep order
    rows = await db.scalars(select(Asset).where(Asset.owner_id == user.id, Asset.id.in_(ids)))
    found = {a.id: a for a in rows}
    failed: list[BulkFailure] = []
    done: list[Asset] = []
    now = utcnow()
    for asset_id in ids:
        asset = found.get(asset_id)
        if asset is None:  # includes other people's assets: never reveal they exist
            failed.append(BulkFailure(id=asset_id, reason="not_found"))
            continue
        if body.action == "purge" and asset.deleted_at is None:
            # Purge is for emptying the trash: a stale selection must never wipe live photos.
            failed.append(BulkFailure(id=asset_id, reason="not_in_trash"))
            continue
        if body.action == "delete":
            if asset.deleted_at is None:
                asset.deleted_at = now
        elif body.action == "restore":
            asset.deleted_at = None
        elif body.action == "move":
            if asset.deleted_at is not None:
                failed.append(BulkFailure(id=asset_id, reason="in_trash"))
                continue
            asset.folder_id = body.folder_id
        done.append(asset)
    if body.action == "purge":
        await jobs.purge_assets(db, done)
    else:
        await db.commit()
    return BulkOut(ok=len(done), failed=failed)


# ---------- discovery (static paths: must stay above /{asset_id}) ----------


@router.get("/on-this-day", response_model=list[YearGroup])
async def on_this_day(
    user: CurrentUser, db: DB, day: Annotated[date | None, Query(alias="date")] = None
) -> list[YearGroup]:
    """Photos and videos from this calendar day in earlier years, newest year first.

    Built from plain range comparisons (one UTC day per earlier year) instead of
    EXTRACT/strftime, so the same SQL runs on Postgres and SQLite and uses the timeline index.
    """
    day = day or datetime.now(UTC).date()
    base = [
        Asset.owner_id == user.id,
        Asset.deleted_at.is_(None),
        Asset.kind.in_([AssetKind.photo, AssetKind.video]),
    ]
    oldest = await db.scalar(select(func.min(Asset.sort_at)).where(*base))
    if oldest is None:
        return []
    ranges: list[ColumnElement[bool]] = []
    for year in range(day.year - 1, max(oldest.year, day.year - 100, 1) - 1, -1):
        try:
            start = datetime(year, day.month, day.day, tzinfo=UTC)
        except ValueError:  # 29 February in a non-leap year
            continue
        end = start.replace(hour=23, minute=59, second=59, microsecond=999999)
        ranges.append(and_(Asset.sort_at >= start, Asset.sort_at <= end))
    if not ranges:
        return []
    rows = await db.scalars(
        select(Asset)
        .where(*base, or_(*ranges))
        .order_by(Asset.sort_at.desc(), Asset.id.desc())
        .limit(ON_THIS_DAY_CAP)
    )
    groups: dict[int, list[AssetOut]] = {}
    for asset in rows:
        groups.setdefault(asset.sort_at.year, []).append(AssetOut.model_validate(asset))
    return [YearGroup(year=year, items=items) for year, items in groups.items()]


@router.get("/map", response_model=list[MapPoint])
async def map_points(user: CurrentUser, db: DB, bbox: str | None = None) -> list[MapPoint]:
    """Coordinates of ready assets that have GPS, newest first, capped at 5000."""
    conditions = [
        Asset.owner_id == user.id,
        Asset.deleted_at.is_(None),
        Asset.status == AssetStatus.ready,
        Asset.lat.is_not(None),
        Asset.lon.is_not(None),
    ]
    if bbox is not None:
        conditions += _bbox_conditions(bbox)
    rows = await db.execute(
        select(Asset.id, Asset.lat, Asset.lon)
        .where(*conditions)
        .order_by(Asset.sort_at.desc(), Asset.id.desc())
        .limit(MAP_CAP)
    )
    return [MapPoint(id=i, lat=lat, lon=lon) for i, lat, lon in rows]


@search_router.get("", response_model=AssetPage)
async def search(
    user: CurrentUser,
    db: DB,
    q: Annotated[str | None, Query(max_length=255)] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    kind: AssetKind | None = None,
    bbox: str | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> AssetPage:
    q = q.strip() if q else None
    if not (q or from_ or to or kind or bbox):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Give at least one search filter")
    conditions: list[ColumnElement[bool]] = [Asset.owner_id == user.id, Asset.deleted_at.is_(None)]
    if q:
        # lower() + LIKE behaves the same on Postgres and SQLite (ILIKE is Postgres only);
        # autoescape keeps % and _ in the query literal.
        conditions.append(func.lower(Asset.original_name).contains(q.lower(), autoescape=True))
    if from_:
        conditions.append(Asset.sort_at >= _to_utc(from_))
    if to:
        conditions.append(Asset.sort_at <= _to_utc(to))
    if kind:
        conditions.append(Asset.kind == kind)
    if bbox:
        conditions += _bbox_conditions(bbox)
    return await _page(db, conditions, Asset.sort_at, cursor, limit)


@trash_router.get("", response_model=AssetPage)
async def list_trash(
    user: CurrentUser,
    db: DB,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> AssetPage:
    """Soft-deleted assets, most recently deleted first."""
    conditions = [Asset.owner_id == user.id, Asset.deleted_at.is_not(None)]
    return await _page(db, conditions, Asset.deleted_at, cursor, limit)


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
    conditions: list[ColumnElement[bool]] = [Asset.owner_id == user.id, Asset.deleted_at.is_(None)]
    if folder_id:
        conditions.append(Asset.folder_id == folder_id)
    elif kind:
        conditions.append(Asset.kind == kind)
        if root_only:
            conditions.append(Asset.folder_id.is_(None))
    else:
        conditions += [
            Asset.kind.in_([AssetKind.photo, AssetKind.video]),
            Asset.folder_id.is_(None),
        ]
    return await _page(db, conditions, Asset.sort_at, cursor, limit)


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
    # Trashed assets keep their thumbnails so the trash screen can show what it holds.
    asset = await _owned_asset(db, user.id, asset_id, include_trashed=True)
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


@router.patch("/{asset_id}", response_model=AssetOut)
async def patch_asset(asset_id: uuid.UUID, body: AssetPatch, user: CurrentUser, db: DB) -> Asset:
    """Rename and/or move. `"folder_id": null` moves to the root; leaving it out keeps it."""
    asset = await _owned_asset(db, user.id, asset_id)
    if body.original_name is not None:
        asset.original_name = body.original_name  # display name only, never a disk path
    if "folder_id" in body.model_fields_set:
        if body.folder_id is not None:
            await owned_folder(db, user.id, body.folder_id)
        asset.folder_id = body.folder_id
    await db.commit()
    return asset


@router.post("/{asset_id}/restore", response_model=AssetOut)
async def restore_asset(asset_id: uuid.UUID, user: CurrentUser, db: DB) -> Asset:
    """Take an asset out of the trash. Restoring one that is not trashed is a no-op."""
    asset = await _owned_asset(db, user.id, asset_id, include_trashed=True)
    asset.deleted_at = None
    await db.commit()
    return asset


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(
    asset_id: uuid.UUID, user: CurrentUser, db: DB, permanent: bool = False
) -> None:
    """Soft delete: the file stays on disk until the daily purge removes it after 30 days.

    `?permanent=true` removes the row, the original and the thumbnails right away, and also
    works on items already in the trash.
    """
    asset = await _owned_asset(db, user.id, asset_id, include_trashed=permanent)
    if permanent:
        await jobs.purge_assets(db, [asset])
        return
    asset.deleted_at = utcnow()
    await db.commit()
