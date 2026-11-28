import uuid
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import update

from app import jobs, storage
from app.db import SessionLocal
from app.models import Asset, utcnow
from app.worker import WorkerSettings, purge_trash_job
from tests.conftest import Headers, Run
from tests.helpers import put_file, put_photo


def _files_of(run: Run, asset_id: str) -> list[Path]:
    async def _load() -> str:
        async with SessionLocal() as db:
            asset = await db.get(Asset, uuid.UUID(asset_id))
            assert asset is not None
            return asset.storage_path

    return [
        storage.abs_path(run(_load)),
        storage.abs_path(storage.thumb_rel(uuid.UUID(asset_id), "thumb")),
        storage.abs_path(storage.thumb_rel(uuid.UUID(asset_id), "preview")),
    ]


def _age_trash(run: Run, asset_id: str, days: int) -> None:
    async def _update() -> None:
        async with SessionLocal() as db:
            await db.execute(
                update(Asset)
                .where(Asset.id == uuid.UUID(asset_id))
                .values(deleted_at=utcnow() - timedelta(days=days))
            )
            await db.commit()

    run(_update)


def test_trash_lists_most_recently_deleted_first(client: TestClient, user: Headers) -> None:
    a, b, c, kept = (put_file(client, user, f"{n}.txt") for n in "abck")
    assert a["deleted_at"] is None
    for asset in (b, a, c):
        assert client.delete(f"/api/assets/{asset['id']}", headers=user).status_code == 204
    page = client.get("/api/trash", headers=user).json()
    assert {x["id"] for x in page["items"]} == {a["id"], b["id"], c["id"]}
    assert all(x["deleted_at"] is not None for x in page["items"])
    assert page["next_cursor"] is None
    stamps = [x["deleted_at"] for x in page["items"]]
    assert stamps == sorted(stamps, reverse=True)
    assert kept["id"] not in {x["id"] for x in page["items"]}
    # Trashed items are hidden everywhere else.
    assert client.get(f"/api/assets/{a['id']}", headers=user).status_code == 404
    assert client.get(f"/api/assets/{a['id']}/original", headers=user).status_code == 404


def test_trash_pagination_and_order(client: TestClient, user: Headers, run: Run) -> None:
    made = [put_file(client, user, f"t{i}.txt")["id"] for i in range(5)]
    for i, asset_id in enumerate(made):
        client.delete(f"/api/assets/{asset_id}", headers=user)
        _age_trash(run, asset_id, days=i)  # made[0] deleted most recently
    seen: list[str] = []
    cursor = None
    while True:
        url = "/api/trash?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url, headers=user).json()
        seen += [x["id"] for x in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == made
    assert client.get("/api/trash?cursor=junk", headers=user).status_code == 400
    assert client.get("/api/trash?limit=0", headers=user).status_code == 422


def test_restore(client: TestClient, user: Headers) -> None:
    asset = put_file(client, user)
    client.delete(f"/api/assets/{asset['id']}", headers=user)
    r = client.post(f"/api/assets/{asset['id']}/restore", headers=user)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == asset["id"] and r.json()["deleted_at"] is None
    assert client.get(f"/api/assets/{asset['id']}", headers=user).status_code == 200
    assert client.get("/api/trash", headers=user).json()["items"] == []
    # Restoring something that is not in the trash is harmless.
    assert client.post(f"/api/assets/{asset['id']}/restore", headers=user).status_code == 200
    assert client.post(f"/api/assets/{uuid.uuid4()}/restore", headers=user).status_code == 404


def test_permanent_delete_removes_row_and_files(
    client: TestClient, user: Headers, run: Run
) -> None:
    live = put_photo(client, user)
    trashed = put_photo(client, user)
    client.delete(f"/api/assets/{trashed['id']}", headers=user)
    for asset in (live, trashed):
        files = _files_of(run, asset["id"])
        assert all(f.exists() for f in files)
        r = client.delete(f"/api/assets/{asset['id']}?permanent=true", headers=user)
        assert r.status_code == 204
        assert not any(f.exists() for f in files)
        assert client.post(f"/api/assets/{asset['id']}/restore", headers=user).status_code == 404
        again = client.delete(f"/api/assets/{asset['id']}?permanent=true", headers=user)
        assert again.status_code == 404
    assert client.get("/api/trash", headers=user).json()["items"] == []


def test_soft_delete_keeps_files_and_reupload_after_purge(
    client: TestClient, user: Headers, run: Run
) -> None:
    data = uuid.uuid4().bytes
    asset = put_file(client, user, "doc.txt", data)
    files = _files_of(run, asset["id"])
    client.delete(f"/api/assets/{asset['id']}", headers=user)
    assert files[0].exists()
    # Without the flag, deleting something already in the trash stays a 404 as before.
    assert client.delete(f"/api/assets/{asset['id']}", headers=user).status_code == 404
    client.delete(f"/api/assets/{asset['id']}?permanent=true", headers=user)
    # The dedup record is gone too: the same bytes are a brand-new asset.
    again = put_file(client, user, "doc.txt", data)
    assert again["id"] != asset["id"]


def test_trash_isolation(client: TestClient, user: Headers, other: Headers, run: Run) -> None:
    asset = put_file(client, user)
    client.delete(f"/api/assets/{asset['id']}", headers=user)
    files = _files_of(run, asset["id"])
    assert client.get("/api/trash", headers=other).json()["items"] == []
    assert client.post(f"/api/assets/{asset['id']}/restore", headers=other).status_code == 404
    r = client.delete(f"/api/assets/{asset['id']}?permanent=true", headers=other)
    assert r.status_code == 404
    assert files[0].exists()
    assert [x["id"] for x in client.get("/api/trash", headers=user).json()["items"]] == [
        asset["id"]
    ]


def test_purge_job_removes_only_expired_trash(client: TestClient, user: Headers, run: Run) -> None:
    old = put_photo(client, user)
    recent = put_file(client, user)
    live = put_file(client, user)
    for asset in (old, recent):
        client.delete(f"/api/assets/{asset['id']}", headers=user)
    _age_trash(run, old["id"], days=31)
    _age_trash(run, recent["id"], days=29)
    old_files = _files_of(run, old["id"])
    recent_files = _files_of(run, recent["id"])

    assert run(purge_trash_job, {}) >= 1
    assert not any(f.exists() for f in old_files)
    assert recent_files[0].exists()
    assert [x["id"] for x in client.get("/api/trash", headers=user).json()["items"]] == [
        recent["id"]
    ]
    assert client.get(f"/api/assets/{live['id']}", headers=user).status_code == 200
    assert run(jobs.purge_expired_trash) == 0  # nothing left to do


def test_worker_schedules_the_cleanup_jobs() -> None:
    names = {job.name for job in WorkerSettings.cron_jobs}
    assert names == {"cron:purge_trash_job", "cron:purge_uploads_job"}
    daily = next(j for j in WorkerSettings.cron_jobs if j.name == "cron:purge_trash_job")
    assert daily.hour is not None and daily.minute is not None  # once a day


def test_trashed_photo_keeps_its_thumbnail(
    client: TestClient, user: Headers, other: Headers
) -> None:
    photo = put_photo(client, user)
    client.delete(f"/api/assets/{photo['id']}", headers=user)
    thumb = f"/api/assets/{photo['id']}/thumbnail"
    assert client.get(thumb, headers=user).status_code == 200  # the trash grid needs it
    assert client.get(thumb, headers=other).status_code == 404
    assert client.get(f"/api/assets/{photo['id']}/original", headers=user).status_code == 404
