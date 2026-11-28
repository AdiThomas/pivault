"""Reinstalling the app or logging in again must not make the phone re-upload everything."""

import os
import uuid

from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.models import Asset, Device
from tests.conftest import Headers, Run
from tests.helpers import put_file

ADMIN = {"email": "ad@example.com", "password": "correct horse battery staple"}


def _login(client: TestClient, device_name: str | None) -> dict:
    r = client.post("/api/auth/login", json={**ADMIN, "device_name": device_name})
    assert r.status_code == 200, r.text
    return r.json()


def _devices_named(run: Run, name: str) -> int:
    async def _count() -> int:
        from sqlalchemy import func, select

        async with SessionLocal() as db:
            return await db.scalar(select(func.count()).where(Device.name == name)) or 0

    return run(_count)


def _new_device(run: Run, headers: Headers) -> str:
    """A Device row for a test user (those cannot log in: no password)."""
    from app.security import decode_access_token

    user_id = decode_access_token(headers["Authorization"].split()[1])
    assert user_id is not None
    device_id = uuid.uuid4()

    async def _insert() -> None:
        async with SessionLocal() as db:
            db.add(Device(id=device_id, user_id=user_id, name="phone"))
            await db.commit()

    run(_insert)
    return str(device_id)


def _phone_ids(run: Run, asset_id: str) -> tuple[str | None, str | None]:
    async def _load() -> tuple[str | None, str | None]:
        async with SessionLocal() as db:
            asset = await db.get(Asset, uuid.UUID(asset_id))
            assert asset is not None
            return (str(asset.device_id) if asset.device_id else None), asset.device_asset_id

    return run(_load)


def _missing(client: TestClient, headers: Headers, device_id: str, ids: list[str]) -> list[str]:
    r = client.post(
        "/api/assets/check",
        headers=headers,
        json={"device_id": device_id, "device_asset_ids": ids},
    )
    assert r.status_code == 200, r.text
    return r.json()["missing"]


def test_login_reuses_the_device_with_the_same_name(client: TestClient, run: Run) -> None:
    name = f"iPhone {uuid.uuid4()}"
    first = _login(client, name)
    again = _login(client, name)
    assert first["device_id"] == again["device_id"]
    assert _devices_named(run, name) == 1
    other = _login(client, f"{name} (2)")
    assert other["device_id"] != first["device_id"]
    assert _login(client, None)["device_id"] is None


def test_reinstall_keeps_backed_up_photos_present(client: TestClient, run: Run) -> None:
    name = f"iPhone {uuid.uuid4()}"
    login = _login(client, name)
    auth = {"Authorization": f"Bearer {login['access_token']}"}
    local = f"local-{uuid.uuid4()}"
    data = os.urandom(80)
    asset = put_file(
        client, auth, "r.bin", data, device_id=login["device_id"], device_asset_id=local
    )

    # Reinstall: the app has no saved device id and logs in again with the same name.
    relogin = _login(client, name)
    auth2 = {"Authorization": f"Bearer {relogin['access_token']}"}
    assert _missing(client, auth2, relogin["device_id"], [local, "new-one"]) == ["new-one"]
    client.delete(f"/api/assets/{asset['id']}?permanent=true", headers=auth2)


def test_dedup_hit_records_the_phone_ids(client: TestClient, user: Headers, run: Run) -> None:
    device_id = _new_device(run, user)
    data = os.urandom(90)
    first = put_file(client, user, "web.bin", data)  # e.g. uploaded from Files, no phone ids
    assert _phone_ids(run, first["id"]) == (None, None)
    assert _missing(client, user, device_id, ["L1"]) == ["L1"]

    r = client.post(
        "/api/assets",
        headers=user,
        files={"file": ("again.bin", data)},
        data={"device_id": device_id, "device_asset_id": "L1"},
    )
    assert r.json()["duplicate"] is True and r.json()["asset"]["id"] == first["id"]
    assert _phone_ids(run, first["id"]) == (device_id, "L1")
    assert _missing(client, user, device_id, ["L1"]) == []


def test_dedup_hit_leaves_ids_that_are_taken(client: TestClient, user: Headers, run: Run) -> None:
    device_id = _new_device(run, user)
    owner_data = os.urandom(60)
    owner = put_file(client, user, "a.bin", owner_data, device_id=device_id, device_asset_id="L2")
    data = os.urandom(70)
    plain = put_file(client, user, "b.bin", data)
    # Same local id already names another asset: the duplicate keeps no phone ids.
    r = client.post(
        "/api/assets",
        headers=user,
        files={"file": ("b2.bin", data)},
        data={"device_id": device_id, "device_asset_id": "L2"},
    )
    assert r.json()["duplicate"] is True and r.json()["asset"]["id"] == plain["id"]
    assert _phone_ids(run, plain["id"]) == (None, None)

    # An asset that already has phone ids keeps them, even when another device re-sends it.
    device2 = _new_device(run, user)
    r = client.post(
        "/api/assets",
        headers=user,
        files={"file": ("a2.bin", owner_data)},
        data={"device_id": device2, "device_asset_id": "X"},
    )
    assert r.json()["duplicate"] is True and r.json()["asset"]["id"] == owner["id"]
    assert _phone_ids(run, owner["id"]) == (device_id, "L2")
