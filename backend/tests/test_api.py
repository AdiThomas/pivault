from tests.helpers import jpeg_bytes, mp4_bytes


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_requires_auth(client):
    assert client.get("/api/assets").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_wrong_password(client):
    r = client.post("/api/auth/login", json={"email": "ad@example.com", "password": "nope"})
    assert r.status_code == 401


def test_me(client, auth):
    assert client.get("/api/me", headers=auth).json()["email"] == "ad@example.com"


def test_refresh_rotates(client, login):
    r = client.post("/api/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert r.status_code == 200
    new = r.json()
    assert new["refresh_token"] != login["refresh_token"]
    # The old token was used once and is now dead.
    again = client.post("/api/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert again.status_code == 401


def test_photo_upload_processing_and_dedup(client, auth, login):
    data = jpeg_bytes()
    r = client.post(
        "/api/assets",
        headers=auth,
        files={"file": ("IMG_0001.JPG", data, "image/jpeg")},
        data={"device_id": login["device_id"], "device_asset_id": "local-1"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["duplicate"] is False
    asset = body["asset"]
    assert asset["kind"] == "photo"
    assert asset["status"] == "ready"
    assert (asset["width"], asset["height"]) == (1200, 800)
    assert asset["taken_at"].startswith("2025-07-14T18:30:00")
    assert round(asset["lat"], 2) == 43.54 and round(asset["lon"], 2) == -80.25

    thumb = client.get(f"/api/assets/{asset['id']}/thumbnail", headers=auth)
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/webp"
    preview = client.get(f"/api/assets/{asset['id']}/thumbnail?size=preview", headers=auth)
    assert preview.status_code == 200

    # Same bytes again: no new asset.
    r2 = client.post("/api/assets", headers=auth, files={"file": ("copy.jpg", data, "image/jpeg")})
    assert r2.status_code == 201
    assert r2.json() == {"asset": r2.json()["asset"], "duplicate": True}
    assert r2.json()["asset"]["id"] == asset["id"]


def test_check_reports_missing(client, auth, login):
    r = client.post(
        "/api/assets/check",
        headers=auth,
        json={"device_id": login["device_id"], "device_asset_ids": ["local-1", "local-2"]},
    )
    assert r.status_code == 200
    assert r.json()["missing"] == ["local-2"]


def test_original_supports_range(client, auth):
    items = client.get("/api/assets", headers=auth).json()["items"]
    aid = items[0]["id"]
    full = client.get(f"/api/assets/{aid}/original", headers=auth)
    assert full.status_code == 200
    part = client.get(f"/api/assets/{aid}/original", headers={**auth, "Range": "bytes=0-99"})
    assert part.status_code == 206
    assert len(part.content) == 100
    assert part.content == full.content[:100]


def test_video_upload_gets_poster(client, auth):
    r = client.post(
        "/api/assets", headers=auth, files={"file": ("clip.mp4", mp4_bytes(), "video/mp4")}
    )
    assert r.status_code == 201, r.text
    asset = r.json()["asset"]
    assert asset["kind"] == "video"
    assert asset["status"] == "ready"
    assert 2.5 < asset["duration_s"] < 3.5
    assert client.get(f"/api/assets/{asset['id']}/thumbnail", headers=auth).status_code == 200


def test_timeline_pagination(client, auth):
    for i, day in enumerate(["01", "02", "03"]):
        data = jpeg_bytes(color=(i * 60, 10, 10), exif_date=f"2024:01:{day} 12:00:00")
        client.post("/api/assets", headers=auth, files={"file": (f"p{i}.jpg", data, "image/jpeg")})

    seen, cursor = [], None
    while True:
        url = "/api/assets?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url, headers=auth).json()
        seen += page["items"]
        cursor = page["next_cursor"]
        if not cursor:
            break
    ids = [a["id"] for a in seen]
    assert len(ids) == len(set(ids)) == 5  # 3 new photos + earlier photo + video
    sort_keys = [a["sort_at"] for a in seen]
    assert sort_keys == sorted(sort_keys, reverse=True)


def test_folders_and_files(client, auth):
    r = client.post("/api/folders", headers=auth, json={"name": "School"})
    assert r.status_code == 201
    folder_id = r.json()["id"]
    assert client.post("/api/folders", headers=auth, json={"name": "School"}).status_code == 409

    up = client.post(
        "/api/assets",
        headers=auth,
        files={"file": ("notes.pdf", b"%PDF-1.4 fake", "application/pdf")},
        data={"folder_id": folder_id},
    )
    assert up.status_code == 201
    assert up.json()["asset"]["kind"] == "file"

    listing = client.get(f"/api/assets?folder_id={folder_id}", headers=auth).json()
    assert [a["original_name"] for a in listing["items"]] == ["notes.pdf"]
    top = client.get("/api/folders", headers=auth).json()
    assert [f["name"] for f in top] == ["School"]
    # Files in folders stay out of the photo timeline.
    timeline = client.get("/api/assets?limit=200", headers=auth).json()["items"]
    assert all(a["kind"] != "file" for a in timeline)


def test_delete_hides_asset(client, auth):
    r = client.post(
        "/api/assets",
        headers=auth,
        files={"file": ("gone.jpg", jpeg_bytes(color=(1, 2, 3)), "image/jpeg")},
    )
    aid = r.json()["asset"]["id"]
    assert client.delete(f"/api/assets/{aid}", headers=auth).status_code == 204
    assert client.get(f"/api/assets/{aid}", headers=auth).status_code == 404


def test_stats(client, auth):
    s = client.get("/api/stats", headers=auth).json()
    assert s["photos"] >= 4 and s["videos"] == 1 and s["files"] == 1
    assert s["bytes_used"] > 0 and s["disk_total_bytes"] > 0
