"""Where bytes live on disk. The server picks every path; client filenames never touch the FS."""

import hashlib
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from app.config import get_settings

CHUNK = 1024 * 1024  # 1 MiB


def root() -> Path:
    return get_settings().storage_root


def abs_path(relative: str) -> Path:
    return root() / relative


def thumb_rel(asset_id: uuid.UUID, size: str) -> str:
    return f"pivault/thumbs/{str(asset_id)[:2]}/{asset_id}_{size}.webp"


def safe_ext(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    return ext if ext[1:].isalnum() and len(ext) <= 10 else ""


async def save_upload_to_temp(upload: UploadFile) -> tuple[Path, str, int]:
    """Stream an upload to a temp file while hashing it. Returns (temp path, sha256, size)."""
    tmp_dir = root() / "pivault" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f"{uuid.uuid4()}.part"
    digest = hashlib.sha256()
    size = 0
    limit = get_settings().max_upload_bytes
    try:
        with tmp_path.open("wb") as out:
            while chunk := await upload.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "File too large")
                digest.update(chunk)
                out.write(chunk)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path, digest.hexdigest(), size


def commit_original(tmp_path: Path, asset_id: uuid.UUID, filename: str, when: datetime) -> str:
    """Move a finished temp file into originals/YYYY/MM/. Returns the relative path."""
    when = when.astimezone(UTC)
    rel = f"pivault/originals/{when:%Y}/{when:%m}/{asset_id}{safe_ext(filename)}"
    dest = abs_path(rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(tmp_path, dest)  # atomic on the same filesystem
    except OSError:
        shutil.move(tmp_path, dest)  # mergerfs may place tmp and dest on different disks
    return rel


def tus_path(upload_id: uuid.UUID) -> Path:
    return root() / "pivault" / "tmp" / "tus" / str(upload_id)


def sha256_file(path: Path) -> str:
    """Blocking: call through asyncio.to_thread for anything large."""
    digest = hashlib.sha256()
    with path.open("rb") as src:
        while chunk := src.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def delete_asset_files(asset_id: uuid.UUID, storage_path: str) -> None:
    """Remove an original and its thumbnails. Missing files are fine (already gone)."""
    from app import media  # local import: media pulls in Pillow

    abs_path(storage_path).unlink(missing_ok=True)
    for size in media.SIZES:
        abs_path(thumb_rel(asset_id, size)).unlink(missing_ok=True)


def disk_usage() -> tuple[int, int]:
    root().mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(root())
    return usage.total, usage.free
