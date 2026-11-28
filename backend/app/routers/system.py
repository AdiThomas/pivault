from fastapi import APIRouter
from sqlalchemy import func, select

from app import storage
from app.config import get_settings
from app.deps import DB, CurrentUser
from app.models import Asset, AssetKind
from app.schemas import StatsOut

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/stats", response_model=StatsOut)
async def stats(user: CurrentUser, db: DB) -> StatsOut:
    rows = await db.execute(
        select(Asset.kind, func.count(), func.coalesce(func.sum(Asset.size_bytes), 0))
        .where(Asset.owner_id == user.id, Asset.deleted_at.is_(None))
        .group_by(Asset.kind)
    )
    counts = {k: (n, b) for k, n, b in rows}
    total, free = storage.disk_usage()
    min_free = get_settings().min_free_bytes
    return StatsOut(
        photos=counts.get(AssetKind.photo, (0, 0))[0],
        videos=counts.get(AssetKind.video, (0, 0))[0],
        files=counts.get(AssetKind.file, (0, 0))[0],
        bytes_used=sum(b for _, b in counts.values()),
        disk_total_bytes=total,
        disk_free_bytes=free,
        min_free_bytes=min_free,
        low_space=free < min_free,
    )
