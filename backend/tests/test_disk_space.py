"""Free-space guard: uploads stop with 507 before the disk (the SD card, today) fills up."""

import hashlib
import io
import os
import uuid
from collections.abc import Callable

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient

from app import storage
from app.config import get_settings
from app.routers import uploads as uploads_router
from tests.conftest import Headers, Run
from tests.helpers import tus_meta

TUS = {"Tus-Resumable": "1.0.0"}
OCTET = {"Content-Type": "application/offset+octet-stream"}
GIB = 1024**3
RESERVE = 10 * GIB


@pytest.fixture
def free_space(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """Pretend storage_root has `free` bytes free (reserve: the 10 GiB default)."""
    monkeypatch.setattr(get_settings(), "min_free_bytes", RESERVE)

    def _set(free: int) -> None:
        monkeypatch.setattr(storage, "disk_usage", lambda: (100 * GIB, free))

    _set(50 * GIB)
    return _set


def _create(client: TestClient, headers: Headers, length: int):
    return client.post(
        "/api/uploads",
        headers={
            **headers,
            **TUS,
            "Upload-Length": str(length),
            "Upload-Metadata": tus_meta(filename="f.bin"),
        },
    )


def _patch(client: TestClient, headers: Headers, url: str, offset: int, data):
    return client.patch(
        url, headers={**headers, **TUS, **OCTET, "Upload-Offset": str(offset)}, content=data
    )


def test_default_reserve_is_10_gib(monkeypatch: pytest.MonkeyPatch) -> None:
    settings_cls = type(get_settings())
    assert settings_cls.model_fields["min_free_bytes"].default == 10 * GIB
    # Compose passes settings missing from .env as empty strings: those mean "default".
    monkeypatch.setenv("PIVAULT_MIN_FREE_BYTES", "")
    assert settings_cls().min_free_bytes == 10 * GIB
    monkeypatch.setenv("PIVAULT_MIN_FREE_BYTES", "123")
    assert settings_cls().min_free_bytes == 123


def test_ensure_space_boundaries(free_space: Callable[[int], None]) -> None:
    free_space(RESERVE + 100)
    storage.ensure_space(100)  # lands exactly on the reserve: allowed
    with pytest.raises(HTTPException) as exc:
        storage.ensure_space(101)
    assert exc.value.status_code == 507
    assert "free space" in exc.value.detail and "reserve" in exc.value.detail
    assert not storage.low_space()
    free_space(RESERVE - 1)
    assert storage.low_space()


def test_tus_creation_is_refused_when_the_file_would_not_fit(
    client: TestClient, user: Headers, free_space: Callable[[int], None]
) -> None:
    free_space(RESERVE + 1000)
    r = _create(client, user, 1001)
    assert r.status_code == 507, r.text
    assert "Not enough free space" in r.json()["detail"]
    assert r.headers["Tus-Resumable"] == "1.0.0"
    assert _create(client, user, 1000).status_code == 201
    # An empty file needs no space.
    free_space(RESERVE - 1)
    assert _create(client, user, 0).status_code == 201


def test_tus_patch_is_refused_before_writing(
    client: TestClient, user: Headers, free_space: Callable[[int], None]
) -> None:
    url = _create(client, user, 10).headers["Location"]
    assert _patch(client, user, url, 0, b"12345").status_code == 204
    free_space(RESERVE + 4)  # the remaining 5 bytes no longer fit
    r = _patch(client, user, url, 5, b"67890")
    assert r.status_code == 507
    assert client.head(url, headers=user).headers["Upload-Offset"] == "5"
    free_space(50 * GIB)
    done = _patch(client, user, url, 5, b"67890")
    assert done.status_code == 204 and "Upload-Asset-Id" in done.headers


class _FakeRequest:
    """Just enough of a Request for _append: a body that arrives in several pieces."""

    def __init__(self, pieces: list[bytes]) -> None:
        self.pieces = pieces

    async def stream(self):
        for piece in self.pieces:
            yield piece


def test_tus_append_stops_mid_stream(run: Run, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "min_free_bytes", RESERVE)
    monkeypatch.setattr(storage, "SPACE_CHECK_EVERY", storage.CHUNK)
    monkeypatch.setattr(storage, "disk_usage", lambda: (100 * GIB, RESERVE - 1))
    pieces = [os.urandom(storage.CHUNK) for _ in range(3)]
    path = tmp_path / "upload"
    path.touch()
    hasher = hashlib.sha256()

    async def _go() -> tuple[int, str]:
        return await uploads_router._append(
            _FakeRequest(pieces), path, 0, storage.CHUNK * 3, hasher
        )

    written, outcome = run(_go)
    assert (written, outcome) == (storage.CHUNK, "no_space")
    assert path.read_bytes() == pieces[0]
    assert hasher.hexdigest() == hashlib.sha256(pieces[0]).hexdigest()


def test_tus_patch_low_space_mid_stream(
    client: TestClient, user: Headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Space runs out while a PATCH streams: bytes written so far are kept and recorded."""
    monkeypatch.setattr(get_settings(), "min_free_bytes", RESERVE)
    monkeypatch.setattr(storage, "SPACE_CHECK_EVERY", storage.CHUNK)
    calls = {"n": 0}

    def shrinking() -> tuple[int, int]:
        calls["n"] += 1  # 1st call: the pre-write check; later: checks while streaming
        return 100 * GIB, (50 * GIB if calls["n"] == 1 else RESERVE - 1)

    data = os.urandom(storage.CHUNK * 2)
    url = _create(client, user, len(data) + 10).headers["Location"]
    monkeypatch.setattr(storage, "disk_usage", shrinking)
    r = _patch(client, user, url, 0, data)
    assert r.status_code == 507, r.text
    assert client.head(url, headers=user).headers["Upload-Offset"] == str(len(data))

    # The last bytes arrive while space is still low: complete, so it finalizes anyway.
    calls["n"] = 0
    done = _patch(client, user, url, len(data), b"0123456789")
    assert done.status_code == 204, done.text
    got = client.get(f"/api/assets/{done.headers['Upload-Asset-Id']}/original", headers=user)
    assert got.content == data + b"0123456789"


def test_multipart_refused_by_content_length(
    client: TestClient, user: Headers, free_space: Callable[[int], None]
) -> None:
    free_space(RESERVE + 10)
    r = client.post("/api/assets", headers=user, files={"file": ("a.bin", os.urandom(4096))})
    assert r.status_code == 507
    assert "Not enough free space" in r.json()["detail"]
    assert client.get("/api/stats", headers=user).json()["files"] == 0
    free_space(50 * GIB)
    ok = client.post("/api/assets", headers=user, files={"file": ("a.bin", os.urandom(4096))})
    assert ok.status_code == 201


def test_multipart_aborts_mid_stream(
    client: TestClient, user: Headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "min_free_bytes", RESERVE)
    monkeypatch.setattr(storage, "SPACE_CHECK_EVERY", 64 * 1024)
    calls = {"n": 0}

    def shrinking() -> tuple[int, int]:
        calls["n"] += 1  # the Content-Length check passes, the in-stream check does not
        return 100 * GIB, (50 * GIB if calls["n"] == 1 else RESERVE - 1)

    monkeypatch.setattr(storage, "disk_usage", shrinking)
    r = client.post("/api/assets", headers=user, files={"file": ("big.bin", os.urandom(256_000))})
    assert r.status_code == 507, r.text
    assert calls["n"] >= 2
    monkeypatch.setattr(storage, "disk_usage", lambda: (100 * GIB, 50 * GIB))
    assert client.get("/api/stats", headers=user).json()["files"] == 0


def test_other_routes_are_not_guarded(
    client: TestClient, user: Headers, free_space: Callable[[int], None]
) -> None:
    free_space(0)
    assert client.get("/api/assets", headers=user).status_code == 200
    r = client.post("/api/folders", headers=user, json={"name": f"f-{uuid.uuid4()}"})
    assert r.status_code == 201


def test_save_to_temp_aborts_and_cleans_up(
    run: Run, monkeypatch: pytest.MonkeyPatch, free_space: Callable[[int], None]
) -> None:
    monkeypatch.setattr(storage, "SPACE_CHECK_EVERY", storage.CHUNK)
    free_space(RESERVE)
    tmp_dir = storage.root() / "pivault" / "tmp"
    before = set(tmp_dir.glob("*.part")) if tmp_dir.exists() else set()

    async def _save() -> None:
        await storage.save_upload_to_temp(
            UploadFile(io.BytesIO(os.urandom(storage.CHUNK * 2)), filename="x")
        )

    with pytest.raises(HTTPException) as exc:
        run(_save)
    assert exc.value.status_code == 507
    assert set(tmp_dir.glob("*.part")) == before


def test_stats_report_the_reserve(
    client: TestClient, user: Headers, free_space: Callable[[int], None]
) -> None:
    s = client.get("/api/stats", headers=user).json()
    assert (s["min_free_bytes"], s["low_space"], s["disk_free_bytes"]) == (RESERVE, False, 50 * GIB)
    free_space(RESERVE - 1)
    assert client.get("/api/stats", headers=user).json()["low_space"] is True
