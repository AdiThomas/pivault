import uuid

from fastapi.testclient import TestClient

from tests.conftest import Headers
from tests.helpers import put_file


def _mk(client: TestClient, headers: Headers, name: str, parent: str | None = None) -> str:
    r = client.post("/api/folders", headers=headers, json={"name": name, "parent_id": parent})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_get_folder_with_breadcrumbs(client: TestClient, user: Headers) -> None:
    a = _mk(client, user, "A")
    b = _mk(client, user, "B", a)
    c = _mk(client, user, "C", b)
    r = client.get(f"/api/folders/{c}", headers=user)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["id"], body["name"], body["parent_id"]) == (c, "C", b)
    assert "created_at" in body
    assert body["path"] == [{"id": a, "name": "A"}, {"id": b, "name": "B"}, {"id": c, "name": "C"}]
    assert client.get(f"/api/folders/{a}", headers=user).json()["path"] == [{"id": a, "name": "A"}]
    assert client.get(f"/api/folders/{uuid.uuid4()}", headers=user).status_code == 404


def test_rename_folder(client: TestClient, user: Headers) -> None:
    a = _mk(client, user, "A")
    _mk(client, user, "Taken")
    r = client.patch(f"/api/folders/{a}", headers=user, json={"name": "  Renamed "})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Renamed" and r.json()["parent_id"] is None
    assert (
        client.patch(f"/api/folders/{a}", headers=user, json={"name": "Taken"}).status_code == 409
    )
    # Renaming to its own name is not a clash with itself.
    assert (
        client.patch(f"/api/folders/{a}", headers=user, json={"name": "Renamed"}).status_code == 200
    )
    assert client.patch(f"/api/folders/{a}", headers=user, json={"name": "  "}).status_code == 422
    assert client.patch(f"/api/folders/{a}", headers=user, json={}).json()["name"] == "Renamed"


def test_move_folder(client: TestClient, user: Headers) -> None:
    a = _mk(client, user, "A")
    b = _mk(client, user, "B", a)
    c = _mk(client, user, "C", b)
    d = _mk(client, user, "D")

    # Into itself or anything below it: refused.
    for target in (a, b, c):
        r = client.patch(f"/api/folders/{a}", headers=user, json={"parent_id": target})
        assert r.status_code == 400, r.text
    assert (
        client.patch(
            f"/api/folders/{a}", headers=user, json={"parent_id": str(uuid.uuid4())}
        ).status_code
        == 404
    )

    r = client.patch(f"/api/folders/{c}", headers=user, json={"parent_id": d})
    assert r.status_code == 200 and r.json()["parent_id"] == d
    assert [p["name"] for p in client.get(f"/api/folders/{c}", headers=user).json()["path"]] == [
        "D",
        "C",
    ]

    # Name clash in the destination, for nested and for top-level targets.
    _mk(client, user, "B", d)
    assert client.patch(f"/api/folders/{b}", headers=user, json={"parent_id": d}).status_code == 409
    _mk(client, user, "C")
    assert (
        client.patch(f"/api/folders/{c}", headers=user, json={"parent_id": None}).status_code == 409
    )
    # Move and rename in one go; explicit null = top level.
    r = client.patch(f"/api/folders/{c}", headers=user, json={"parent_id": None, "name": "C2"})
    assert r.status_code == 200
    assert (r.json()["parent_id"], r.json()["name"]) == (None, "C2")
    # parent_id absent: stays put.
    r = client.patch(f"/api/folders/{b}", headers=user, json={"name": "B2"})
    assert r.json()["parent_id"] == a


def test_delete_folder_trashes_subtree_assets(client: TestClient, user: Headers) -> None:
    a = _mk(client, user, "A")
    b = _mk(client, user, "B", a)
    c = _mk(client, user, "C", b)
    keep = _mk(client, user, "Keep")
    in_a = put_file(client, user, "a.txt", folder_id=a)["id"]
    in_c = put_file(client, user, "c.txt", folder_id=c)["id"]
    in_keep = put_file(client, user, "k.txt", folder_id=keep)["id"]
    at_root = put_file(client, user, "r.txt")["id"]
    already = put_file(client, user, "gone.txt", folder_id=b)["id"]
    client.delete(f"/api/assets/{already}", headers=user)
    before = client.get("/api/trash", headers=user).json()["items"][0]["deleted_at"]

    assert client.delete(f"/api/folders/{a}", headers=user).status_code == 204

    for folder in (a, b, c):
        assert client.get(f"/api/folders/{folder}", headers=user).status_code == 404
    assert [f["name"] for f in client.get("/api/folders", headers=user).json()] == ["Keep"]
    trash = {x["id"]: x for x in client.get("/api/trash", headers=user).json()["items"]}
    assert set(trash) == {in_a, in_c, already}
    assert all(x["folder_id"] is None for x in trash.values())
    assert trash[already]["deleted_at"] == before  # original trash date kept
    assert client.get(f"/api/assets/{in_keep}", headers=user).json()["folder_id"] == keep
    assert client.get(f"/api/assets/{at_root}", headers=user).status_code == 200
    # Restored assets come back at the root, and the name is free again.
    assert client.post(f"/api/assets/{in_c}/restore", headers=user).json()["folder_id"] is None
    _mk(client, user, "A")
    assert client.delete(f"/api/folders/{a}", headers=user).status_code == 404


def test_folder_isolation(client: TestClient, user: Headers, other: Headers) -> None:
    mine = _mk(client, user, "Mine")
    asset = put_file(client, user, folder_id=mine)["id"]
    theirs = _mk(client, other, "Theirs")

    assert client.get(f"/api/folders/{mine}", headers=other).status_code == 404
    assert (
        client.patch(f"/api/folders/{mine}", headers=other, json={"name": "x"}).status_code == 404
    )
    assert client.delete(f"/api/folders/{mine}", headers=other).status_code == 404
    # Cannot move my folder under someone else's, nor create one there.
    assert (
        client.patch(f"/api/folders/{mine}", headers=user, json={"parent_id": theirs}).status_code
        == 404
    )
    r = client.post("/api/folders", headers=user, json={"name": "x", "parent_id": theirs})
    assert r.status_code == 404
    # Same name for two different owners is fine.
    assert (
        client.patch(f"/api/folders/{theirs}", headers=other, json={"name": "Mine"}).status_code
        == 200
    )

    assert client.get(f"/api/folders/{mine}", headers=user).json()["name"] == "Mine"
    assert client.get(f"/api/assets/{asset}", headers=user).json()["folder_id"] == mine
