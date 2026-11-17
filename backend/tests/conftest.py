import os
import tempfile
from pathlib import Path

# Configure before the app (and its DB engine) is imported.
_tmp = Path(tempfile.mkdtemp(prefix="pivault-test-"))
os.environ.update(
    PIVAULT_DATABASE_URL=f"sqlite+aiosqlite:///{_tmp / 'test.db'}",
    PIVAULT_STORAGE_ROOT=str(_tmp / "storage"),
    PIVAULT_PROCESS_INLINE="true",
    PIVAULT_JWT_SECRET="test-secret-that-is-at-least-32-bytes-long",
    PIVAULT_ADMIN_EMAIL="ad@example.com",
    PIVAULT_ADMIN_PASSWORD="correct horse battery staple",
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def login(client):
    r = client.post(
        "/api/auth/login",
        json={
            "email": "ad@example.com",
            "password": "correct horse battery staple",
            "device_name": "Ad's iPhone",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(scope="session")
def auth(login):
    return {"Authorization": f"Bearer {login['access_token']}"}
