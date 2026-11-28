import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import case, delete, select, update
from sqlalchemy.exc import IntegrityError

from app.deps import DB, CurrentUser
from app.models import Asset, Folder, utcnow
from app.schemas import Crumb, FolderDetail, FolderIn, FolderOut, FolderPatch

router = APIRouter(prefix="/api/folders", tags=["folders"])


async def _owned_folder(db: DB, user_id: uuid.UUID, folder_id: uuid.UUID) -> Folder:
    folder = await db.get(Folder, folder_id)
    if folder is None or folder.owner_id != user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Folder not found")
    return folder


async def _parent_map(db: DB, user_id: uuid.UUID) -> dict[uuid.UUID, tuple[str, uuid.UUID | None]]:
    """id -> (name, parent_id) for all of a user's folders. A personal vault has few enough
    folders that walking the tree in Python beats a recursive CTE for clarity."""
    rows = await db.execute(
        select(Folder.id, Folder.name, Folder.parent_id).where(Folder.owner_id == user_id)
    )
    return {fid: (name, parent_id) for fid, name, parent_id in rows}


def _subtree(
    tree: dict[uuid.UUID, tuple[str, uuid.UUID | None]], root: uuid.UUID
) -> set[uuid.UUID]:
    children: dict[uuid.UUID | None, list[uuid.UUID]] = {}
    for fid, (_, parent_id) in tree.items():
        children.setdefault(parent_id, []).append(fid)
    found, todo = {root}, [root]
    while todo:
        for child in children.get(todo.pop(), []):
            if child not in found:
                found.add(child)
                todo.append(child)
    return found


async def _name_taken(
    db: DB, user_id: uuid.UUID, parent_id: uuid.UUID | None, name: str, skip: uuid.UUID | None
) -> bool:
    # Unique constraints treat NULL parents as distinct, so check names explicitly.
    q = select(Folder.id).where(
        Folder.owner_id == user_id,
        Folder.name == name,
        Folder.parent_id == parent_id if parent_id else Folder.parent_id.is_(None),
    )
    if skip:
        q = q.where(Folder.id != skip)
    return await db.scalar(q) is not None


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
        await _owned_folder(db, user.id, body.parent_id)
    name = body.name.strip()
    if await _name_taken(db, user.id, body.parent_id, name, skip=None):
        raise HTTPException(status.HTTP_409_CONFLICT, "A folder with that name exists")
    folder = Folder(owner_id=user.id, parent_id=body.parent_id, name=name)
    db.add(folder)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A folder with that name exists") from exc
    return folder


@router.get("/{folder_id}", response_model=FolderDetail)
async def get_folder(folder_id: uuid.UUID, user: CurrentUser, db: DB) -> FolderDetail:
    """The folder plus `path`: breadcrumbs from the top level down to this folder."""
    folder = await _owned_folder(db, user.id, folder_id)
    tree = await _parent_map(db, user.id)
    path: list[Crumb] = []
    cursor: uuid.UUID | None = folder.id
    while cursor is not None and cursor in tree and len(path) <= len(tree):
        name, parent_id = tree[cursor]
        path.append(Crumb(id=cursor, name=name))
        cursor = parent_id
    path.reverse()
    return FolderDetail(
        id=folder.id,
        name=folder.name,
        parent_id=folder.parent_id,
        created_at=folder.created_at,
        path=path,
    )


@router.patch("/{folder_id}", response_model=FolderOut)
async def patch_folder(
    folder_id: uuid.UUID, body: FolderPatch, user: CurrentUser, db: DB
) -> Folder:
    """Rename and/or move. `"parent_id": null` moves to the top level; leaving it out keeps it."""
    folder = await _owned_folder(db, user.id, folder_id)
    name = folder.name
    if body.name is not None:
        name = body.name
    parent_id = folder.parent_id
    if "parent_id" in body.model_fields_set:
        parent_id = body.parent_id
        if parent_id is not None:
            await _owned_folder(db, user.id, parent_id)
            if parent_id in _subtree(await _parent_map(db, user.id), folder.id):
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "Cannot move a folder into itself or its subfolders",
                )
    if await _name_taken(db, user.id, parent_id, name, skip=folder.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "A folder with that name exists")
    folder.name, folder.parent_id = name, parent_id
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "A folder with that name exists") from exc
    return folder


@router.delete("/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_folder(folder_id: uuid.UUID, user: CurrentUser, db: DB) -> None:
    """Remove the folder and everything below it. Assets anywhere in the subtree go to the
    trash (unfiled, so a restore puts them at the root); nothing is erased from disk here."""
    folder = await _owned_folder(db, user.id, folder_id)
    doomed = _subtree(await _parent_map(db, user.id), folder.id)
    await db.execute(
        update(Asset)
        .where(Asset.owner_id == user.id, Asset.folder_id.in_(doomed))
        .values(
            folder_id=None,
            # Keep the original trash date of anything that was already deleted.
            deleted_at=case((Asset.deleted_at.is_(None), utcnow()), else_=Asset.deleted_at),
        )
    )
    # One statement for the whole subtree: Postgres checks the self-referencing FK at the end
    # of the statement, and SQLite (tests) does not enforce ON DELETE CASCADE by default.
    await db.execute(delete(Folder).where(Folder.owner_id == user.id, Folder.id.in_(doomed)))
    await db.commit()
