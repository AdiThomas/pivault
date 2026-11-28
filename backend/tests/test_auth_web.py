from fastapi.testclient import TestClient

from app.config import get_settings

CREDS = {"email": "ad@example.com", "password": "correct horse battery staple"}
COOKIE = "pivault_refresh"


def _set_cookie(response) -> str:
    return response.headers.get("set-cookie", "")


def test_cookie_login_sets_httponly_cookie(client: TestClient) -> None:
    r = client.post("/api/auth/login", json={**CREDS, "use_cookie": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["refresh_token"] == "" and body["access_token"]
    header = _set_cookie(r)
    assert header.startswith(f"{COOKIE}=")
    lowered = header.lower()
    assert "httponly" in lowered and "samesite=strict" in lowered and "path=/api/auth" in lowered
    assert f"max-age={get_settings().refresh_token_days * 86400}" in lowered
    assert "secure" not in lowered  # PIVAULT_COOKIE_SECURE=false in tests
    me = client.get("/api/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200


def test_cookie_is_secure_by_default(client: TestClient, monkeypatch) -> None:
    assert type(get_settings()).model_fields["cookie_secure"].default is True
    monkeypatch.setattr(get_settings(), "cookie_secure", True)
    r = client.post("/api/auth/login", json={**CREDS, "use_cookie": True})
    assert "; secure" in _set_cookie(r).lower()


def test_json_login_is_unchanged(client: TestClient) -> None:
    for payload in (CREDS, {**CREDS, "use_cookie": False}):
        r = client.post("/api/auth/login", json=payload)
        assert r.status_code == 200
        assert r.json()["refresh_token"] and "set-cookie" not in r.headers
        assert set(r.json()) == {"access_token", "refresh_token", "token_type", "device_id"}


def test_cookie_refresh_rotates_the_cookie(client: TestClient) -> None:
    client.post("/api/auth/login", json={**CREDS, "use_cookie": True})
    first = client.cookies.get(COOKIE)
    assert first

    r = client.post("/api/auth/refresh")  # no body at all
    assert r.status_code == 200, r.text
    assert r.json()["refresh_token"] == "" and r.json()["access_token"]
    second = client.cookies.get(COOKIE)
    assert second and second != first

    # An empty JSON body or an empty refresh_token also falls back to the cookie.
    assert client.post("/api/auth/refresh", json={}).status_code == 200
    assert client.post("/api/auth/refresh", json={"refresh_token": ""}).status_code == 200

    # The first cookie value was used once and is dead, in the cookie or in a body.
    client.cookies.clear()
    assert (
        client.post("/api/auth/refresh", headers={"Cookie": f"{COOKIE}={first}"}).status_code == 401
    )
    assert client.post("/api/auth/refresh", json={"refresh_token": first}).status_code == 401


def test_refresh_without_any_token_is_401(client: TestClient) -> None:
    assert client.post("/api/auth/refresh").status_code == 401
    assert client.post("/api/auth/refresh", json={}).status_code == 401
    assert client.post("/api/auth/refresh", json={"refresh_token": "nope"}).status_code == 401


def test_body_token_wins_and_stays_in_json_mode(client: TestClient) -> None:
    token = client.post("/api/auth/login", json=CREDS).json()["refresh_token"]
    client.post("/api/auth/login", json={**CREDS, "use_cookie": True})
    r = client.post("/api/auth/refresh", json={"refresh_token": token})
    assert r.status_code == 200
    assert r.json()["refresh_token"] not in ("", token)
    assert "set-cookie" not in r.headers


def test_logout_with_cookie(client: TestClient) -> None:
    client.post("/api/auth/login", json={**CREDS, "use_cookie": True})
    value = client.cookies.get(COOKIE)
    r = client.post("/api/auth/logout")
    assert r.status_code == 204
    cleared = _set_cookie(r).lower()
    assert cleared.startswith(f"{COOKIE}=") and "max-age=0" in cleared
    assert "path=/api/auth" in cleared
    assert client.cookies.get(COOKIE) is None
    # The token itself is revoked, not just forgotten by the browser.
    assert (
        client.post("/api/auth/refresh", headers={"Cookie": f"{COOKIE}={value}"}).status_code == 401
    )


def test_logout_with_body_token(client: TestClient) -> None:
    token = client.post("/api/auth/login", json=CREDS).json()["refresh_token"]
    assert client.post("/api/auth/logout", json={"refresh_token": token}).status_code == 204
    assert client.post("/api/auth/refresh", json={"refresh_token": token}).status_code == 401
    # Logging out twice, with garbage, or with nothing is still a quiet 204.
    assert client.post("/api/auth/logout", json={"refresh_token": token}).status_code == 204
    assert client.post("/api/auth/logout", json={"refresh_token": "junk"}).status_code == 204
    assert client.post("/api/auth/logout").status_code == 204


def test_login_rate_limit(client: TestClient) -> None:
    bad = {"email": "ad@example.com", "password": "wrong"}
    codes = [client.post("/api/auth/login", json=bad).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
