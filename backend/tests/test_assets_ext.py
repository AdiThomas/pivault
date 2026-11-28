import uuid

import pytest
from fastapi.testclient import TestClient

from tests.conftest import Headers
from tests.helpers import put_file, put_photo

MISSING = str(uuid.uuid4())


def _folder(client: TestClient, headers: Headers, name: str = "Docs") -> str:
    r = client.post("/api/folders", headers=headers, json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/trash"),
        ("POST", f"/api/assets/{MISSING}/restore"),
        ("DELETE", f"/api/assets/{MISSING}?permanent=true"),
        ("PATCH", f"/api/assets/{MISSING}"),
        ("POST", "/api/assets/bulk"),
        ("GET", "/api/search?q=a"),
        ("GET", "/api/assets/on-this-day"),
        ("GET", "/api/assets/map"),
        ("GET", f"/api/folders/{MISSING}"),
        ("PATCH", f"/api/folders/{MISSING}"),
        ("DELETE", f"/api/folders/{MISSING}"),
        ("OPTIONS", "/api/uploads"),
        ("POST", "/api/uploads"),
        ("HEAD", f"/api/uploads/{MISSING}"),
        ("PATCH", f"/api/uploads/{MISSING}"),
        ("DELETE", f"/api/uploads/{MISSING}"),
    ],
)
def test_new_endpoints_require_auth(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path).status_code == 401
    bad = client.request(method, path, headers={"Authorization": "Bearer junk"})
    assert bad.status_code == 401


# ---------- PATCH /assets/{id} ----------


def test_patch_asset_rename_and_move(client: TestClient, user: Headers) -> None:
    asset = put_file(client, user, "old.txt")
    folder_id = _folder(client, user)

    r = client.patch(
        f"/api/assets/{asset['id']}", headers=user, json={"original_name": " new.txt "}
    )
    assert r.status_code == 200, r.text
    assert r.json()["original_name"] == "new.txt"
    assert r.json()["folder_id"] is None

    r = client.patch(f"/api/assets/{asset['id']}", headers=user, json={"folder_id": folder_id})
    assert r.json()["folder_id"] == folder_id
    assert r.json()["original_name"] == "new.txt"

    # folder_id absent: the asset stays where it is.
    r = client.patch(f"/api/assets/{asset['id']}", headers=user, json={"original_name": "x.txt"})
    assert r.json()["folder_id"] == folder_id
    # Empty body changes nothing.
    r = client.patch(f"/api/assets/{asset['id']}", headers=user, json={})
    assert (r.json()["folder_id"], r.json()["original_name"]) == (folder_id, "x.txt")

    # Explicit null: back to the root.
    r = client.patch(f"/api/assets/{asset['id']}", headers=user, json={"folder_id": None})
    assert r.status_code == 200
    assert r.json()["folder_id"] is None


def test_patch_asset_validation(client: TestClient, user: Headers) -> None:
    asset = put_file(client, user)
    url = f"/api/assets/{asset['id']}"
    assert client.patch(url, headers=user, json={"original_name": "   "}).status_code == 422
    assert client.patch(url, headers=user, json={"original_name": "a\nb"}).status_code == 422
    assert client.patch(url, headers=user, json={"original_name": "x" * 256}).status_code == 422
    assert client.patch(url, headers=user, json={"folder_id": MISSING}).status_code == 404
    assert client.patch(f"/api/assets/{MISSING}", headers=user, json={}).status_code == 404
    # Trashed assets cannot be edited.
    client.delete(url, headers=user)
    assert client.patch(url, headers=user, json={"original_name": "y"}).status_code == 404


def test_patch_asset_rename_never_touches_disk(client: TestClient, user: Headers) -> None:
    asset = put_file(client, user, "a.txt", b"payload-" + uuid.uuid4().bytes)
    r = client.patch(
        f"/api/assets/{asset['id']}", headers=user, json={"original_name": "../../etc/passwd"}
    )
    assert r.status_code == 200
    got = client.get(f"/api/assets/{asset['id']}/original", headers=user)
    assert got.status_code == 200 and got.content.startswith(b"payload-")


def test_patch_asset_isolation(client: TestClient, user: Headers, other: Headers) -> None:
    asset = put_file(client, user, "mine.txt")
    their_folder = _folder(client, other)
    url = f"/api/assets/{asset['id']}"
    assert client.patch(url, headers=other, json={"original_name": "x"}).status_code == 404
    # Cannot move my asset into somebody else's folder.
    assert client.patch(url, headers=user, json={"folder_id": their_folder}).status_code == 404
    assert client.get(url, headers=user).json()["original_name"] == "mine.txt"


# ---------- bulk ----------


def test_bulk_actions(client: TestClient, user: Headers) -> None:
    a, b, c = (put_file(client, user, f"{n}.txt")["id"] for n in "abc")
    folder_id = _folder(client, user)

    r = client.post(
        "/api/assets/bulk",
        headers=user,
        json={"action": "move", "ids": [a, b, MISSING, a], "folder_id": folder_id},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": 2, "failed": [{"id": MISSING, "reason": "not_found"}]}
    listed = client.get(f"/api/assets?folder_id={folder_id}", headers=user).json()["items"]
    assert {x["id"] for x in listed} == {a, b}

    r = client.post("/api/assets/bulk", headers=user, json={"action": "delete", "ids": [a, c]})
    assert r.json() == {"ok": 2, "failed": []}
    assert {x["id"] for x in client.get("/api/trash", headers=user).json()["items"]} == {a, c}

    # Trashed assets cannot be moved; "move" without folder_id means the root.
    r = client.post("/api/assets/bulk", headers=user, json={"action": "move", "ids": [a, b]})
    assert r.json() == {"ok": 1, "failed": [{"id": a, "reason": "in_trash"}]}
    assert client.get(f"/api/assets/{b}", headers=user).json()["folder_id"] is None

    r = client.post("/api/assets/bulk", headers=user, json={"action": "restore", "ids": [a]})
    assert r.json()["ok"] == 1
    assert client.get(f"/api/assets/{a}", headers=user).json()["deleted_at"] is None

    # Purge only empties the trash: the live asset (a) is refused and kept, c is removed.
    r = client.post("/api/assets/bulk", headers=user, json={"action": "purge", "ids": [a, c]})
    assert r.json() == {"ok": 1, "failed": [{"id": a, "reason": "not_in_trash"}]}
    assert client.get(f"/api/assets/{a}", headers=user).status_code == 200
    assert client.get("/api/trash", headers=user).json()["items"] == []
    assert client.get(f"/api/assets/{b}", headers=user).status_code == 200
    # Permanent single delete still works on a live asset.
    assert client.delete(f"/api/assets/{a}?permanent=true", headers=user).status_code == 204
    assert client.get(f"/api/assets/{a}", headers=user).status_code == 404


def test_bulk_validation(client: TestClient, user: Headers) -> None:
    url = "/api/assets/bulk"
    assert (
        client.post(url, headers=user, json={"action": "nuke", "ids": [MISSING]}).status_code == 422
    )
    assert client.post(url, headers=user, json={"action": "delete", "ids": []}).status_code == 422
    too_many = [str(uuid.uuid4()) for _ in range(501)]
    assert (
        client.post(url, headers=user, json={"action": "delete", "ids": too_many}).status_code
        == 422
    )
    r = client.post(
        url, headers=user, json={"action": "move", "ids": [MISSING], "folder_id": MISSING}
    )
    assert r.status_code == 404


def test_bulk_isolation(client: TestClient, user: Headers, other: Headers) -> None:
    mine = put_file(client, user)["id"]
    their_folder = _folder(client, other)
    for action in ("delete", "purge", "restore", "move"):
        r = client.post("/api/assets/bulk", headers=other, json={"action": action, "ids": [mine]})
        assert r.json() == {"ok": 0, "failed": [{"id": mine, "reason": "not_found"}]}
    r = client.post(
        "/api/assets/bulk",
        headers=user,
        json={"action": "move", "ids": [mine], "folder_id": their_folder},
    )
    assert r.status_code == 404
    got = client.get(f"/api/assets/{mine}", headers=user)
    assert got.status_code == 200 and got.json()["deleted_at"] is None


# ---------- search ----------


def test_search_filters(client: TestClient, user: Headers, other: Headers) -> None:
    beach = put_photo(client, user, "Beach_Day.JPG", exif_date="2022:06:01 12:00:00")
    city = put_photo(client, user, "city.jpg", exif_date="2023:06:01 12:00:00", gps=False)
    pdf = put_file(client, user, "beach-notes_100%.pdf", mime="application/pdf")
    put_photo(client, other, "beach-theirs.jpg")
    trashed = put_photo(client, user, "beach-trashed.jpg")
    client.delete(f"/api/assets/{trashed['id']}", headers=user)

    def ids(query: str) -> list[str]:
        r = client.get(f"/api/search?{query}", headers=user)
        assert r.status_code == 200, r.text
        return [a["id"] for a in r.json()["items"]]

    # Case-insensitive substring; other users and the trash never show up.
    assert set(ids("q=BEACH")) == {beach["id"], pdf["id"]}
    assert ids("q=beach&kind=photo") == [beach["id"]]
    # % and _ are literal characters, not wildcards.
    assert ids("q=100%25") == [pdf["id"]]
    assert ids("q=h_D") == [beach["id"]]
    assert ids("q=c%25y") == []
    assert set(ids("kind=photo")) == {beach["id"], city["id"]}
    # Date window on sort_at, inclusive, with and without an explicit zone.
    assert ids("from=2022-01-01T00:00:00Z&to=2022-12-31T23:59:59Z") == [beach["id"]]
    assert ids("from=2023-01-01T00:00:00&to=2023-12-31T00:00:00") == [city["id"]]
    assert ids("to=2022-06-01T14:00:00%2B02:00") == [beach["id"]]  # = 12:00 UTC
    assert ids("to=2022-06-01T13:59:59%2B02:00") == []
    # helpers.jpeg_bytes puts GPS at about 43.54, -80.25 (Guelph).
    assert ids("bbox=-81,43,-80,44&kind=photo") == [beach["id"]]
    assert ids("bbox=-10,43,10,44") == []
    assert beach["id"] in ids("bbox=170,43,-80,44")  # box crossing the antimeridian


def test_search_validation_and_paging(client: TestClient, user: Headers) -> None:
    assert client.get("/api/search", headers=user).status_code == 400
    assert client.get("/api/search?q=%20%20", headers=user).status_code == 400
    assert client.get("/api/search?limit=5", headers=user).status_code == 400
    for bad in ("1,2,3", "a,b,c,d", "-181,0,0,1", "0,50,1,40", "0,0,1,91", "nan,0,1,1"):
        assert client.get(f"/api/search?bbox={bad}", headers=user).status_code == 400, bad
    assert client.get("/api/search?q=a&cursor=junk", headers=user).status_code == 400
    assert client.get("/api/search?kind=audio", headers=user).status_code == 422

    made = [put_file(client, user, f"page-{i}.txt")["id"] for i in range(5)]
    seen: list[str] = []
    cursor = None
    while True:
        url = "/api/search?q=page-&limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url, headers=user).json()
        assert len(page["items"]) <= 2
        seen += [a["id"] for a in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert sorted(seen) == sorted(made) and len(seen) == 5


# ---------- on this day / map ----------


def test_on_this_day(client: TestClient, user: Headers, other: Headers) -> None:
    y2020 = put_photo(client, user, exif_date="2020:03:15 00:00:00")
    y2021a = put_photo(client, user, exif_date="2021:03:15 08:00:00")
    y2021b = put_photo(client, user, exif_date="2021:03:15 23:59:59")
    put_photo(client, user, exif_date="2021:03:16 00:00:00")  # next day
    put_photo(client, user, exif_date="2021:04:15 12:00:00")  # other month
    put_photo(client, user, exif_date="2023:03:15 12:00:00")  # same year as the query
    put_photo(client, other, exif_date="2019:03:15 12:00:00")
    gone = put_photo(client, user, exif_date="2018:03:15 12:00:00")
    client.delete(f"/api/assets/{gone['id']}", headers=user)

    r = client.get("/api/assets/on-this-day?date=2023-03-15", headers=user)
    assert r.status_code == 200, r.text
    groups = r.json()
    assert [g["year"] for g in groups] == [2021, 2020]
    assert [a["id"] for a in groups[0]["items"]] == [y2021b["id"], y2021a["id"]]
    assert [a["id"] for a in groups[1]["items"]] == [y2020["id"]]

    assert client.get("/api/assets/on-this-day?date=2020-03-15", headers=user).json() == []
    assert client.get("/api/assets/on-this-day?date=2023-01-01", headers=user).json() == []
    # No date = today; nothing was taken on today's date in an earlier year... or it was,
    # either way the call succeeds and returns a list.
    assert isinstance(client.get("/api/assets/on-this-day", headers=user).json(), list)
    assert client.get("/api/assets/on-this-day?date=nope", headers=user).status_code == 422
    assert (
        client.get("/api/assets/on-this-day?date=2023-03-15", headers=other).json()[0]["year"]
        == 2019
    )


def test_on_this_day_leap_day(client: TestClient, user: Headers) -> None:
    leap = put_photo(client, user, exif_date="2020:02:29 12:00:00")
    put_photo(client, user, exif_date="2021:02:28 12:00:00")
    put_photo(client, user, exif_date="2021:03:01 12:00:00")
    groups = client.get("/api/assets/on-this-day?date=2024-02-29", headers=user).json()
    assert [(g["year"], [a["id"] for a in g["items"]]) for g in groups] == [(2020, [leap["id"]])]
    assert client.get("/api/assets/on-this-day?date=2024-01-01", headers=user).json() == []


def test_map(client: TestClient, user: Headers, other: Headers) -> None:
    with_gps = put_photo(client, user)
    put_photo(client, user, gps=False)
    put_file(client, user)
    put_photo(client, other)
    trashed = put_photo(client, user)
    client.delete(f"/api/assets/{trashed['id']}", headers=user)

    r = client.get("/api/assets/map", headers=user)
    assert r.status_code == 200, r.text
    points = r.json()
    assert [p["id"] for p in points] == [with_gps["id"]]
    assert set(points[0]) == {"id", "lat", "lon"}
    assert round(points[0]["lat"], 2) == 43.54 and round(points[0]["lon"], 2) == -80.25

    assert len(client.get("/api/assets/map?bbox=-81,43,-80,44", headers=user).json()) == 1
    assert client.get("/api/assets/map?bbox=0,0,1,1", headers=user).json() == []
    assert client.get("/api/assets/map?bbox=oops", headers=user).status_code == 400


def test_static_paths_are_not_shadowed(client: TestClient, user: Headers) -> None:
    """/assets/map etc. must not be parsed as /assets/{asset_id} (that would be a 422)."""
    assert client.get("/api/assets/map", headers=user).status_code == 200
    assert client.get("/api/assets/on-this-day", headers=user).status_code == 200
    assert client.post("/api/assets/bulk", headers=user, json={}).status_code == 422
    assert client.post("/api/assets/check", headers=user, json={}).status_code == 422
    assert client.get("/api/assets/not-a-uuid", headers=user).status_code == 422


def test_device_local_id_clash_is_a_duplicate(
    client: TestClient, login: dict, auth: Headers
) -> None:
    """Same phone-local id sent with different bytes: the unique constraint fires and the
    upload resolves to the asset already stored (no orphan file, no 500)."""
    form = {"device_id": login["device_id"], "device_asset_id": f"clash-{uuid.uuid4()}"}
    first = put_file(client, auth, "one.bin", mime="application/x-thing", **form)
    r = client.post(
        "/api/assets",
        headers=auth,
        files={"file": ("two.bin", uuid.uuid4().bytes, "application/x-thing")},
        data=form,
    )
    assert r.status_code == 201, r.text
    assert r.json()["duplicate"] is True and r.json()["asset"]["id"] == first["id"]
    client.delete(f"/api/assets/{first['id']}?permanent=true", headers=auth)
