import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.deps import DB, CurrentUser
from app.models import Folder
from app.schemas import FolderIn, FolderOut

router = APIRouter(prefix="/api/folders", tags=["folders"])


@router.get("", response_model=list[FolderOut])
async def list_folders(
    user: CurrentUser, db: DB, parent_id: uuid.UUID | None = None
) -> list[Folder]:
    """Children of `parent_id`; omit it for top-level folders."""
    q = select(Folder).where(Folder.owner_id == user.id)
    q = q.where(Folder.parent_id == parent_id if parent_id else Folder.parent_id.is_(None))
    return list(await db.scalars(q.order_by(Folder.name)))


@router.post("", response_model=FolderOut, status_code=status.HTTP_201_CREATED)
async def create_folder(body: FolderIn, user: CurrentUser, db: DB) -> Folder:
    if body.parent_id:
        parent = await db.get(Folder, body.parent_id)
        if parent is None or parent.owner_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Parent folder not found")
    name = body.name.strip()
    # Unique constraints treat NULL parents as distinct, so check top-level names explicitly.
    clash = await db.scalar(
        select(Folder.id).where(
            Folder.owner_id == user.id,
            Folder.name == name,
            Folder.parent_id == body.parent_id if body.parent_id else Folder.parent_id.is_(None),
        )
    )
    if clash:
        raise HTTPException(status.HTTP_409_CONFLICT, "A folder with that name exists")
    folder = Folder(owner_id=user.id, parent_id=body.parent_id, name=name)
    db.add(folder)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A folder with that name exists") from exc
    return folder
