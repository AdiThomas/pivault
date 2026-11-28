import hashlib
import os
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app import storage
from app.config import get_settings
from app.db import SessionLocal
from app.models import Asset, Upload, utcnow
from app.routers import uploads as uploads_router
from app.worker import purge_uploads_job
from tests.conftest import Headers, Run
from tests.helpers import jpeg_bytes, put_file, tus_meta

TUS = {"Tus-Resumable": "1.0.0"}
OCTET = {"Content-Type": "application/offset+octet-stream"}


def _create(client: TestClient, headers: Headers, length: int, **meta: str) -> str:
    r = client.post(
        "/api/uploads",
        headers={
            **headers,
            **TUS,
            "Upload-Length": str(length),
            "Upload-Metadata": tus_meta(**meta),
        },
    )
    assert r.status_code == 201, r.text
    assert r.headers["Tus-Resumable"] == "1.0.0"
    location = r.headers["Location"]
    assert location.startswith("/api/uploads/")
    uuid.UUID(location.rsplit("/", 1)[1])
    return location


def _patch(client: TestClient, headers: Headers, url: str, offset: int, data: bytes):
    return client.patch(
        url, headers={**headers, **TUS, **OCTET, "Upload-Offset": str(offset)}, content=data
    )


def _upload_id(url: str) -> uuid.UUID:
    return uuid.UUID(url.rsplit("/", 1)[1])


def test_options_advertises_capabilities(client: TestClient, user: Headers) -> None:
    for url in ("/api/uploads", f"/api/uploads/{uuid.uuid4()}"):
        r = client.options(url, headers=user)
        assert r.status_code == 204
        assert r.headers["Tus-Resumable"] == "1.0.0"
        assert r.headers["Tus-Version"] == "1.0.0"
        assert set(r.headers["Tus-Extension"].split(",")) == {"creation", "termination"}
        assert int(r.headers["Tus-Max-Size"]) == get_settings().max_upload_bytes


def test_resumable_photo_upload_end_to_end(client: TestClient, user: Headers) -> None:
    data = jpeg_bytes(color=tuple(os.urandom(3)), size=(640, 480))
    url = _create(client, user, len(data), filename="IMG_7.JPG", filetype="image/jpeg")

    head = client.head(url, headers={**user, **TUS})
    assert head.status_code == 200
    assert (head.headers["Upload-Offset"], head.headers["Upload-Length"]) == ("0", str(len(data)))
    assert head.headers["Cache-Control"] == "no-store"
    assert head.headers["Tus-Resumable"] == "1.0.0"
    assert head.headers["Upload-Metadata"] == tus_meta(filename="IMG_7.JPG", filetype="image/jpeg")

    cut = len(data) // 3
    first = _patch(client, user, url, 0, data[:cut])
    assert first.status_code == 204, first.text
    assert first.headers["Upload-Offset"] == str(cut)
    assert first.headers["Tus-Resumable"] == "1.0.0"
    assert "Upload-Asset-Id" not in first.headers

    # Wrong offset: refused, nothing written.
    for wrong in (0, cut + 1):
        clash = _patch(client, user, url, wrong, b"zzz")
        assert clash.status_code == 409
        assert clash.headers["Tus-Resumable"] == "1.0.0"
    assert client.head(url, headers=user).headers["Upload-Offset"] == str(cut)

    last = _patch(client, user, url, cut, data[cut:])
    assert last.status_code == 204, last.text
    assert last.headers["Upload-Offset"] == str(len(data))
    assert last.headers["Upload-Duplicate"] == "false"
    asset_id = last.headers["Upload-Asset-Id"]

    asset = client.get(f"/api/assets/{asset_id}", headers=user).json()
    assert (asset["kind"], asset["status"], asset["original_name"]) == (
        "photo",
        "ready",
        "IMG_7.JPG",
    )
    assert (asset["width"], asset["height"], asset["size_bytes"]) == (640, 480, len(data))
    assert client.get(f"/api/assets/{asset_id}/thumbnail", headers=user).status_code == 200
    assert client.get(f"/api/assets/{asset_id}/original", headers=user).content == data

    # The temp file is gone once the asset exists; the upload answers as a tombstone.
    assert not storage.tus_path(_upload_id(url)).exists()
    head = client.head(url, headers=user)
    assert head.status_code == 200
    assert head.headers["Upload-Offset"] == head.headers["Upload-Length"] == str(len(data))
    assert head.headers["Upload-Asset-Id"] == asset_id


def test_tus_shares_dedup_with_plain_upload(client: TestClient, user: Headers) -> None:
    data = os.urandom(300)
    plain = put_file(client, user, "a.bin", data, "application/octet-stream")
    url = _create(client, user, len(data), filename="b.bin")
    r = _patch(client, user, url, 0, data)
    assert r.status_code == 204
    assert r.headers["Upload-Asset-Id"] == plain["id"]
    assert r.headers["Upload-Duplicate"] == "true"
    # And the other way round: tus first, plain second.
    data2 = os.urandom(300)
    url2 = _create(client, user, len(data2), filename="c.bin")
    asset_id = _patch(client, user, url2, 0, data2).headers["Upload-Asset-Id"]
    again = client.post("/api/assets", headers=user, files={"file": ("d.bin", data2)})
    assert again.json()["duplicate"] is True and again.json()["asset"]["id"] == asset_id
    # A duplicate of something in the trash restores it.
    client.delete(f"/api/assets/{asset_id}", headers=user)
    url3 = _create(client, user, len(data2), filename="e.bin")
    assert _patch(client, user, url3, 0, data2).headers["Upload-Duplicate"] == "true"
    assert client.get(f"/api/assets/{asset_id}", headers=user).status_code == 200


def test_tus_metadata_is_applied(client: TestClient, login: dict, auth: Headers) -> None:
    folder = client.post("/api/folders", headers=auth, json={"name": f"tus-{uuid.uuid4()}"}).json()
    data = os.urandom(50)
    local_id = f"tus-local-{uuid.uuid4()}"
    url = _create(
        client,
        auth,
        len(data),
        filename="report.pdf",
        filetype="application/pdf",
        device_id=login["device_id"],
        device_asset_id=local_id,
        created_at="2021-05-06T07:08:09Z",
        folder_id=folder["id"],
    )
    asset_id = _patch(client, auth, url, 0, data).headers["Upload-Asset-Id"]
    asset = client.get(f"/api/assets/{asset_id}", headers=auth).json()
    assert (asset["mime"], asset["kind"], asset["folder_id"]) == (
        "application/pdf",
        "file",
        folder["id"],
    )
    assert asset["sort_at"].startswith("2021-05-06T07:08:09")
    check = client.post(
        "/api/assets/check",
        headers=auth,
        json={"device_id": login["device_id"], "device_asset_ids": [local_id, "nope"]},
    )
    assert check.json()["missing"] == ["nope"]
    # Leave the shared admin account as test_api expects it.
    client.delete(f"/api/folders/{folder['id']}", headers=auth)
    client.delete(f"/api/assets/{asset_id}?permanent=true", headers=auth)


def test_client_filename_never_reaches_the_filesystem(
    client: TestClient, user: Headers, run: Run
) -> None:
    data = os.urandom(40)
    url = _create(client, user, len(data), filename="../../../etc/cron.d/evil.sh")
    asset_id = _patch(client, user, url, 0, data).headers["Upload-Asset-Id"]

    async def _path() -> str:
        async with SessionLocal() as db:
            asset = await db.get(Asset, uuid.UUID(asset_id))
            assert asset is not None
            return asset.storage_path

    rel = run(_path)
    assert rel.startswith("pivault/originals/") and rel.endswith(f"/{asset_id}.sh")
    assert ".." not in rel
    assert storage.abs_path(rel).resolve().is_relative_to(storage.root().resolve())
    assert (
        client.get(f"/api/assets/{asset_id}", headers=user)
        .json()["original_name"]
        .endswith("evil.sh")
    )


def test_empty_file_completes_on_creation(client: TestClient, user: Headers) -> None:
    r = client.post(
        "/api/uploads",
        headers={
            **user,
            **TUS,
            "Upload-Length": "0",
            "Upload-Metadata": tus_meta(filename="e.txt"),
        },
    )
    assert r.status_code == 201
    asset = client.get(f"/api/assets/{r.headers['Upload-Asset-Id']}", headers=user).json()
    assert asset["size_bytes"] == 0 and asset["original_name"] == "e.txt"
    head = client.head(r.headers["Location"], headers=user)
    assert head.headers["Upload-Asset-Id"] == r.headers["Upload-Asset-Id"]


def test_create_validation(client: TestClient, user: Headers, other: Headers, monkeypatch) -> None:
    def post(extra: dict[str, str]) -> int:
        return client.post("/api/uploads", headers={**user, **TUS, **extra}).status_code

    assert post({}) == 400  # Upload-Length is required
    assert post({"Upload-Length": "-5"}) == 400
    assert post({"Upload-Length": "ten"}) == 400
    assert post({"Upload-Length": "5", "Upload-Metadata": "filename !!!not-base64"}) == 400
    assert post({"Upload-Length": "5", "Upload-Metadata": tus_meta(folder_id="nope")}) == 400
    assert post({"Upload-Length": "5", "Upload-Metadata": tus_meta(created_at="yesterday")}) == 400
    assert (
        post({"Upload-Length": "5", "Upload-Metadata": tus_meta(device_asset_id="x" * 256)}) == 400
    )
    missing = str(uuid.uuid4())
    assert post({"Upload-Length": "5", "Upload-Metadata": tus_meta(folder_id=missing)}) == 404
    assert post({"Upload-Length": "5", "Upload-Metadata": tus_meta(device_id=missing)}) == 404
    # Somebody else's folder is as good as missing.
    theirs = client.post("/api/folders", headers=other, json={"name": "T"}).json()["id"]
    assert post({"Upload-Length": "5", "Upload-Metadata": tus_meta(folder_id=theirs)}) == 404
    # A key without a value is legal tus metadata.
    assert (
        post({"Upload-Length": "5", "Upload-Metadata": "is_private,filename " + "YS50eHQ="}) == 201
    )

    monkeypatch.setattr(get_settings(), "max_upload_bytes", 100)
    assert post({"Upload-Length": "101"}) == 413
    assert post({"Upload-Length": "100"}) == 201


def test_unsupported_tus_version(client: TestClient, user: Headers) -> None:
    r = client.post(
        "/api/uploads", headers={**user, "Tus-Resumable": "0.2.2", "Upload-Length": "1"}
    )
    assert r.status_code == 412
    assert r.headers["Tus-Version"] == "1.0.0" and r.headers["Tus-Resumable"] == "1.0.0"


def test_patch_validation(client: TestClient, user: Headers) -> None:
    url = _create(client, user, 10, filename="x.bin")
    wrong_type = client.patch(
        url,
        headers={**user, **TUS, "Content-Type": "application/json", "Upload-Offset": "0"},
        content=b"12345",
    )
    assert wrong_type.status_code == 415
    no_offset = client.patch(url, headers={**user, **TUS, **OCTET}, content=b"12345")
    assert no_offset.status_code == 400
    assert _patch(client, user, f"/api/uploads/{uuid.uuid4()}", 0, b"x").status_code == 404
    assert client.head(url, headers=user).headers["Upload-Offset"] == "0"

    # More bytes than announced: refused, and the file never grows past Upload-Length.
    assert _patch(client, user, url, 0, b"123456").status_code == 204
    over = _patch(client, user, url, 6, b"7890-too-much")
    assert over.status_code == 413
    assert storage.tus_path(_upload_id(url)).stat().st_size <= 10
    assert client.head(url, headers=user).headers["Upload-Offset"] == "6"
    done = _patch(client, user, url, 6, b"7890")
    assert done.status_code == 204 and "Upload-Asset-Id" in done.headers


def test_large_body_is_streamed_in_chunks(client: TestClient, user: Headers) -> None:
    data = os.urandom(storage.CHUNK * 2 + 12345)  # crosses the write-buffer boundary twice

    def chunks():
        for i in range(0, len(data), 70_000):
            yield data[i : i + 70_000]

    url = _create(client, user, len(data), filename="big.bin")
    r = client.patch(url, headers={**user, **TUS, **OCTET, "Upload-Offset": "0"}, content=chunks())
    assert r.status_code == 204, r.text
    got = client.get(f"/api/assets/{r.headers['Upload-Asset-Id']}/original", headers=user)
    assert hashlib.sha256(got.content).digest() == hashlib.sha256(data).digest()


def test_terminate(client: TestClient, user: Headers) -> None:
    url = _create(client, user, 10, filename="x.bin")
    _patch(client, user, url, 0, b"12345")
    path = storage.tus_path(_upload_id(url))
    assert path.exists()
    r = client.delete(url, headers={**user, **TUS})
    assert r.status_code == 204 and r.headers["Tus-Resumable"] == "1.0.0"
    assert not path.exists()
    assert client.head(url, headers=user).status_code == 404
    assert client.delete(url, headers=user).status_code == 404


def test_concurrent_writer_is_locked_out(client: TestClient, user: Headers) -> None:
    url = _create(client, user, 10, filename="x.bin")
    uploads_router._busy.add(_upload_id(url))
    try:
        assert _patch(client, user, url, 0, b"12345").status_code == 423
        assert client.delete(url, headers=user).status_code == 423
    finally:
        uploads_router._busy.discard(_upload_id(url))
    assert _patch(client, user, url, 0, b"12345").status_code == 204


def test_missing_data_file_ends_the_upload(client: TestClient, user: Headers) -> None:
    url = _create(client, user, 10, filename="x.bin")
    storage.tus_path(_upload_id(url)).unlink()
    assert _patch(client, user, url, 0, b"12345").status_code == 410
    assert client.head(url, headers=user).status_code == 404


def test_upload_isolation(client: TestClient, user: Headers, other: Headers) -> None:
    url = _create(client, user, 10, filename="x.bin")
    _patch(client, user, url, 0, b"12345")
    assert client.head(url, headers=other).status_code == 404
    assert _patch(client, other, url, 5, b"67890").status_code == 404
    assert client.delete(url, headers=other).status_code == 404
    assert client.head(url, headers=user).headers["Upload-Offset"] == "5"
    # Same bytes for two users are two separate assets (dedup is per owner).
    data = os.urandom(20)
    ids = []
    for who in (user, other):
        u = _create(client, who, len(data), filename="same.bin")
        r = _patch(client, who, u, 0, data)
        assert r.headers["Upload-Duplicate"] == "false"
        ids.append(r.headers["Upload-Asset-Id"])
    assert ids[0] != ids[1]
    assert client.get(f"/api/assets/{ids[0]}", headers=other).status_code == 404


@pytest.mark.parametrize("method", ["POST", "HEAD", "PATCH", "DELETE", "OPTIONS"])
def test_unauthenticated_responses_still_speak_tus(client: TestClient, method: str) -> None:
    path = "/api/uploads" if method in ("POST", "OPTIONS") else f"/api/uploads/{uuid.uuid4()}"
    r = client.request(method, path)
    assert r.status_code == 401 and r.headers["Tus-Resumable"] == "1.0.0"


def test_stale_uploads_are_purged(client: TestClient, user: Headers, run: Run) -> None:
    stale = _create(client, user, 10, filename="old.bin")
    fresh = _create(client, user, 10, filename="new.bin")
    _patch(client, user, stale, 0, b"12345")

    async def _age(upload_id: uuid.UUID, hours: int) -> None:
        async with SessionLocal() as db:
            await db.execute(
                update(Upload)
                .where(Upload.id == upload_id)
                .values(updated_at=utcnow() - timedelta(hours=hours))
            )
            await db.commit()

    run(_age, _upload_id(stale), 25)
    run(_age, _upload_id(fresh), 23)
    assert run(purge_uploads_job, {}) == 1
    assert client.head(stale, headers=user).status_code == 404
    assert not storage.tus_path(_upload_id(stale)).exists()
    assert client.head(fresh, headers=user).status_code == 200
    assert storage.tus_path(_upload_id(fresh)).exists()
    assert run(purge_uploads_job, {}) == 0


# ---------- incremental hashing, finalize retry, tombstones ----------


def _sha_of(run: Run, asset_id: str) -> str:
    async def _load() -> str:
        async with SessionLocal() as db:
            asset = await db.get(Asset, uuid.UUID(asset_id))
            assert asset is not None
            return asset.sha256

    return run(_load)


def test_final_patch_does_not_reread_the_file(
    client: TestClient, user: Headers, run: Run, monkeypatch
) -> None:
    data = os.urandom(storage.CHUNK + 5000)
    url = _create(client, user, len(data), filename="inc.bin")
    cut = 777
    assert _patch(client, user, url, 0, data[:cut]).status_code == 204

    def no_full_rehash(path):  # pragma: no cover - only runs if the cache is not used
        raise AssertionError("final PATCH re-hashed the whole file")

    monkeypatch.setattr(storage, "sha256_file", no_full_rehash)
    last = _patch(client, user, url, cut, data[cut:])
    assert last.status_code == 204, last.text
    assert _sha_of(run, last.headers["Upload-Asset-Id"]) == hashlib.sha256(data).hexdigest()
    assert _upload_id(url) not in uploads_router._hashes


def test_hash_cache_miss_falls_back_to_a_full_rehash(
    client: TestClient, user: Headers, run: Run, monkeypatch
) -> None:
    data = os.urandom(3000)
    url = _create(client, user, len(data), filename="miss.bin")
    assert _patch(client, user, url, 0, data[:1000]).status_code == 204
    uploads_router._hashes.clear()  # as after an API restart
    assert _patch(client, user, url, 1000, data[1000:2000]).status_code == 204
    assert _upload_id(url) not in uploads_router._hashes  # untracked from now on
    calls = []
    real = storage.sha256_file
    monkeypatch.setattr(storage, "sha256_file", lambda p: calls.append(p) or real(p))
    last = _patch(client, user, url, 2000, data[2000:])
    assert last.status_code == 204
    assert len(calls) == 1
    assert _sha_of(run, last.headers["Upload-Asset-Id"]) == hashlib.sha256(data).hexdigest()


def test_failed_write_keeps_cached_hash_consistent(
    client: TestClient, user: Headers, run: Run, monkeypatch
) -> None:
    """A PATCH whose bytes are never recorded must not poison the running hash."""
    data = os.urandom(2000)
    url = _create(client, user, len(data), filename="fail.bin")
    assert _patch(client, user, url, 0, data[:500]).status_code == 204

    def broken(out, buffer, hasher):
        hasher.update(buffer)  # hashed, then the write blows up
        raise OSError("disk went away")

    monkeypatch.setattr(uploads_router, "_write", broken)
    with pytest.raises(OSError):
        _patch(client, user, url, 500, b"garbage")
    monkeypatch.undo()
    assert client.head(url, headers=user).headers["Upload-Offset"] == "500"
    last = _patch(client, user, url, 500, data[500:])
    assert last.status_code == 204
    assert _sha_of(run, last.headers["Upload-Asset-Id"]) == hashlib.sha256(data).hexdigest()


def test_hash_cache_is_bounded(monkeypatch) -> None:
    monkeypatch.setattr(uploads_router, "HASH_CACHE_SIZE", 2)
    monkeypatch.setattr(uploads_router, "_hashes", type(uploads_router._hashes)())
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for upload_id in (a, b, c):
        uploads_router._remember_hash(upload_id, 1, hashlib.sha256(b"x"))
    assert list(uploads_router._hashes) == [b, c]
    assert uploads_router._hasher_for(a, 1) is None  # evicted, mid-upload: untracked
    assert uploads_router._hasher_for(b, 2) is None  # wrong offset
    assert uploads_router._hasher_for(b, 1) is not None
    assert uploads_router._hasher_for(a, 0) is not None  # offset 0 always starts fresh


def test_failed_finalize_is_retried_with_an_empty_patch(
    client: TestClient, user: Headers, monkeypatch
) -> None:
    data = os.urandom(100)
    url = _create(client, user, len(data), filename="retry.bin")
    real = uploads_router.ingest_file

    async def boom(*args, **kwargs):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(uploads_router, "ingest_file", boom)
    with pytest.raises(RuntimeError):
        _patch(client, user, url, 0, data)
    head = client.head(url, headers=user)
    assert head.headers["Upload-Offset"] == str(len(data))
    assert "Upload-Asset-Id" not in head.headers  # finished receiving, not finalized

    monkeypatch.setattr(uploads_router, "ingest_file", real)
    retry = _patch(client, user, url, len(data), b"")
    assert retry.status_code == 204, retry.text
    asset_id = retry.headers["Upload-Asset-Id"]
    assert retry.headers["Upload-Duplicate"] == "false"
    assert client.get(f"/api/assets/{asset_id}/original", headers=user).content == data


def test_tombstone_lets_a_client_recover_the_asset_id(
    client: TestClient, user: Headers, other: Headers
) -> None:
    data = os.urandom(64)
    url = _create(client, user, len(data), filename="lost.bin")
    asset_id = _patch(client, user, url, 0, data).headers["Upload-Asset-Id"]

    head = client.head(url, headers={**user, **TUS})
    assert head.status_code == 200
    assert head.headers["Upload-Offset"] == str(len(data))
    assert head.headers["Upload-Asset-Id"] == asset_id
    assert client.head(url, headers=other).status_code == 404

    # Re-sending the finishing PATCH is answered again, without data or a new asset.
    again = _patch(client, user, url, len(data), b"")
    assert again.status_code == 204
    assert again.headers["Upload-Asset-Id"] == asset_id
    assert _patch(client, user, url, 0, data).status_code == 409

    # DELETE forgets the tombstone but keeps the asset.
    assert client.delete(url, headers=user).status_code == 204
    assert client.head(url, headers=user).status_code == 404
    assert client.get(f"/api/assets/{asset_id}", headers=user).status_code == 200


def test_tombstones_expire_and_follow_their_asset(
    client: TestClient, user: Headers, run: Run
) -> None:
    urls = []
    for name in ("t1.bin", "t2.bin"):
        data = os.urandom(32)
        url = _create(client, user, len(data), filename=name)
        urls.append((url, _patch(client, user, url, 0, data).headers["Upload-Asset-Id"]))
    (old_url, _), (kept_url, kept_asset) = urls

    async def _age(upload_id: uuid.UUID, hours: int) -> None:
        async with SessionLocal() as db:
            await db.execute(
                update(Upload)
                .where(Upload.id == upload_id)
                .values(updated_at=utcnow() - timedelta(hours=hours))
            )
            await db.commit()

    run(_age, _upload_id(old_url), 25)
    run(_age, _upload_id(kept_url), 23)
    assert run(purge_uploads_job, {}) == 1
    assert client.head(old_url, headers=user).status_code == 404
    assert client.head(kept_url, headers=user).status_code == 200

    # Purging the asset removes its tombstone too.
    assert (
        client.delete(f"/api/assets/{kept_asset}?permanent=true", headers=user).status_code == 204
    )
    assert client.head(kept_url, headers=user).status_code == 404
