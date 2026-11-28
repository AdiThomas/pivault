"""Resumable uploads: tus 1.0.0, core protocol plus the creation and termination extensions.

Bytes are appended to storage_root/pivault/tmp/tus/<upload id> (a server-made UUID; the
client's filename is metadata only). When the last byte lands the file takes the same
ingest path as a plain multipart upload.
"""

import asyncio
import base64
import binascii
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import delete
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import storage
from app.config import get_settings
from app.deps import DB, CurrentUser
from app.ingest import ingest_file, owned_device, owned_folder
from app.models import Device, Folder, Upload, utcnow

TUS_VERSION = "1.0.0"
TUS_EXTENSIONS = "creation,termination"
PATCH_CONTENT_TYPE = "application/offset+octet-stream"
PREFIX = "/api/uploads"

router = APIRouter(prefix=PREFIX, tags=["uploads"])

# Uploads with a PATCH in progress. tus wants one writer per upload; the API runs as a single
# uvicorn process, so an in-process set is enough (a second process would need a DB lock).
_busy: set[uuid.UUID] = set()


class TusHeaderMiddleware:
    """Adds Tus-Resumable to every response under /api/uploads, including 401s and 404s
    that are produced before a route handler runs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(PREFIX):
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Tus-Resumable"] = TUS_VERSION
            await send(message)

        await self.app(scope, receive, send_wrapper)


# ---------- helpers ----------


def _check_version(request: Request) -> None:
    version = request.headers.get("Tus-Resumable")
    if version is not None and version != TUS_VERSION:
        raise HTTPException(
            status.HTTP_412_PRECONDITION_FAILED,
            "Unsupported tus version",
            headers={"Tus-Version": TUS_VERSION},
        )


def _int_header(request: Request, name: str) -> int:
    raw = request.headers.get(name, "")
    if not raw.isascii() or not raw.isdigit():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{name} header missing or invalid")
    return int(raw)


def _parse_metadata(header: str | None) -> dict[str, str]:
    """`key base64value,key2 base64value2` -> dict of decoded text values."""
    meta: dict[str, str] = {}
    for pair in (header or "").split(","):
        pair = pair.strip()
        if not pair:
            continue
        key, _, encoded = pair.partition(" ")
        try:
            meta[key] = base64.b64decode(encoded.strip(), validate=True).decode()
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bad Upload-Metadata") from exc
    return meta


def _encode_metadata(meta: dict[str, str]) -> str:
    return ",".join(f"{k} {base64.b64encode(v.encode()).decode()}".strip() for k, v in meta.items())


def _meta_uuid(meta: dict[str, str], key: str) -> uuid.UUID | None:
    if not meta.get(key):
        return None
    try:
        return uuid.UUID(meta[key])
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Bad {key} in Upload-Metadata") from exc


def _meta_datetime(meta: dict[str, str]) -> datetime | None:
    if not meta.get("created_at"):
        return None
    try:
        return datetime.fromisoformat(meta["created_at"])
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Bad created_at in Upload-Metadata"
        ) from exc


async def _owned_upload(db: DB, user_id: uuid.UUID, upload_id: uuid.UUID) -> Upload:
    upload = await db.get(Upload, upload_id)
    if upload is None or upload.owner_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
    return upload


async def _append(request: Request, path: Path, start: int, room: int) -> tuple[int, str]:
    """Stream the request body onto the file at `start`, never more than `room` bytes.

    Never holds more than about one chunk in memory. Returns (bytes written, outcome) where
    outcome is "ok", "overflow" (body larger than the declared length) or "disconnected";
    whatever was written before either problem is kept so the client can resume.
    """
    written = 0
    outcome = "ok"
    buffer = bytearray()
    with path.open("r+b") as out:
        out.truncate(start)  # drop bytes from a write that was never recorded
        out.seek(start)
        try:
            async for chunk in request.stream():
                if written + len(buffer) + len(chunk) > room:
                    outcome = "overflow"
                    break
                buffer += chunk
                if len(buffer) >= storage.CHUNK:
                    await asyncio.to_thread(out.write, buffer)  # disk I/O off the event loop
                    written += len(buffer)
                    buffer = bytearray()
        except ClientDisconnect:
            outcome = "disconnected"
        if buffer:
            await asyncio.to_thread(out.write, buffer)
            written += len(buffer)
    return written, outcome


async def _finalize(request: Request, db: DB, upload: Upload) -> dict[str, str]:
    """All bytes are here: hash, hand over to the shared ingest path, drop the upload row."""
    upload_id, owner_id, size, meta = upload.id, upload.owner_id, upload.length, dict(upload.meta)
    path = storage.tus_path(upload_id)
    sha256 = await asyncio.to_thread(storage.sha256_file, path)

    # Checked at creation, but the device or folder may have been removed since.
    device_id = _meta_uuid(meta, "device_id")
    if device_id is not None:
        device = await db.get(Device, device_id)
        device_id = device.id if device is not None and device.user_id == owner_id else None
    folder_id = _meta_uuid(meta, "folder_id")
    if folder_id is not None:
        folder = await db.get(Folder, folder_id)
        folder_id = folder.id if folder is not None and folder.owner_id == owner_id else None

    asset, duplicate = await ingest_file(
        db,
        request.app.state.arq,
        owner_id=owner_id,
        tmp_path=path,
        sha256=sha256,
        size=size,
        filename=meta.get("filename") or "upload",
        declared_mime=meta.get("filetype"),
        device_id=device_id,
        device_asset_id=(meta.get("device_asset_id") or None) if device_id else None,
        created_at=_meta_datetime(meta),
        folder_id=folder_id,
    )
    await db.execute(delete(Upload).where(Upload.id == upload_id))
    await db.commit()
    return {"Upload-Asset-Id": str(asset.id), "Upload-Duplicate": "true" if duplicate else "false"}


# ---------- routes ----------


@router.options("")
@router.options("/{upload_id}")
async def tus_options(user: CurrentUser) -> Response:
    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={
            "Tus-Version": TUS_VERSION,
            "Tus-Extension": TUS_EXTENSIONS,
            "Tus-Max-Size": str(get_settings().max_upload_bytes),
        },
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_upload(request: Request, user: CurrentUser, db: DB) -> Response:
    _check_version(request)
    length = _int_header(request, "Upload-Length")
    if length > get_settings().max_upload_bytes:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "File too large")
    meta = _parse_metadata(request.headers.get("Upload-Metadata"))
    if (device_id := _meta_uuid(meta, "device_id")) is not None:
        await owned_device(db, user.id, device_id)
    if (folder_id := _meta_uuid(meta, "folder_id")) is not None:
        await owned_folder(db, user.id, folder_id)
    _meta_datetime(meta)
    if len(meta.get("device_asset_id", "")) > 255:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "device_asset_id too long")

    upload = Upload(owner_id=user.id, length=length, offset=0, meta=meta)
    db.add(upload)
    await db.commit()
    path = storage.tus_path(upload.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()

    headers = {"Location": f"{PREFIX}/{upload.id}", "Upload-Offset": "0"}
    if length == 0:  # nothing to PATCH: an empty file is complete as soon as it is created
        headers |= await _finalize(request, db, upload)
    return Response(status_code=status.HTTP_201_CREATED, headers=headers)


@router.head("/{upload_id}")
async def upload_status(
    upload_id: uuid.UUID, request: Request, user: CurrentUser, db: DB
) -> Response:
    _check_version(request)
    upload = await _owned_upload(db, user.id, upload_id)
    headers = {
        "Upload-Offset": str(upload.offset),
        "Upload-Length": str(upload.length),
        "Cache-Control": "no-store",
    }
    if upload.meta:
        headers["Upload-Metadata"] = _encode_metadata(upload.meta)
    return Response(status_code=status.HTTP_200_OK, headers=headers)


@router.patch("/{upload_id}")
async def append_upload(
    upload_id: uuid.UUID, request: Request, user: CurrentUser, db: DB
) -> Response:
    _check_version(request)
    content_type = request.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if content_type != PATCH_CONTENT_TYPE:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"Content-Type must be {PATCH_CONTENT_TYPE}"
        )
    client_offset = _int_header(request, "Upload-Offset")
    upload = await _owned_upload(db, user.id, upload_id)
    if upload_id in _busy:
        raise HTTPException(status.HTTP_423_LOCKED, "Another request is writing this upload")
    _busy.add(upload_id)
    try:
        if client_offset != upload.offset:
            raise HTTPException(status.HTTP_409_CONFLICT, "Upload-Offset does not match")
        path = storage.tus_path(upload_id)
        if not path.exists():
            await db.delete(upload)
            await db.commit()
            raise HTTPException(status.HTTP_410_GONE, "Upload data is gone; start again")

        # Mark it active first so the idle-upload cleanup leaves a long transfer alone.
        upload.updated_at = utcnow()
        await db.commit()

        written, outcome = await _append(
            request, path, upload.offset, upload.length - upload.offset
        )
        upload.offset += written
        upload.updated_at = utcnow()
        await db.commit()
        if outcome == "overflow":
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Body exceeds the declared Upload-Length"
            )
        if outcome == "disconnected":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Client disconnected")

        headers = {"Upload-Offset": str(upload.offset)}
        if upload.offset == upload.length:
            headers |= await _finalize(request, db, upload)
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=headers)
    finally:
        _busy.discard(upload_id)


@router.delete("/{upload_id}", status_code=status.HTTP_204_NO_CONTENT)
async def terminate_upload(
    upload_id: uuid.UUID, request: Request, user: CurrentUser, db: DB
) -> Response:
    _check_version(request)
    upload = await _owned_upload(db, user.id, upload_id)
    if upload_id in _busy:
        raise HTTPException(status.HTTP_423_LOCKED, "Another request is writing this upload")
    await db.delete(upload)
    await db.commit()
    storage.tus_path(upload_id).unlink(missing_ok=True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
