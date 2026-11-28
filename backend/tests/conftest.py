"""Test setup.

Default: a throwaway SQLite file. Set PIVAULT_TEST_DATABASE_URL (for example
postgresql+asyncpg://user:pass@localhost:5432/pivault_test) to run the same suite against
Postgres; every table in that database is dropped and recreated at session start.
"""

import asyncio
import os
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

# Configure before the app (and its DB engine) is imported.
_tmp = Path(tempfile.mkdtemp(prefix="pivault-test-"))
os.environ.update(
    PIVAULT_DATABASE_URL=os.environ.get("PIVAULT_TEST_DATABASE_URL")
    or f"sqlite+aiosqlite:///{_tmp / 'test.db'}",
    PIVAULT_STORAGE_ROOT=str(_tmp / "storage"),
    PIVAULT_PROCESS_INLINE="true",
    PIVAULT_AUTO_CREATE_TABLES="true",
    PIVAULT_COOKIE_SECURE="false",
    PIVAULT_JWT_SECRET="test-secret-that-is-at-least-32-bytes-long",
    PIVAULT_ADMIN_EMAIL="ad@example.com",
    PIVAULT_ADMIN_PASSWORD="correct horse battery staple",
    PIVAULT_AGENT_FAKE="true",
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import Base, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402
from app.security import create_access_token  # noqa: E402

Headers = dict[str, str]
Run = Callable[..., Any]


async def _reset_database() -> None:
    """Start from nothing, so a reused Postgres database cannot leak state between runs.
    The app lifespan then recreates the tables (PIVAULT_AUTO_CREATE_TABLES=true)."""
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    await engine.dispose()


@pytest.fixture(scope="session")
def client() -> Iterator[TestClient]:
    asyncio.run(_reset_database())
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def run(client: TestClient) -> Run:
    """Run an async function on the app's own event loop (the DB pool lives there)."""

    def _run(fn: Callable[..., Awaitable[Any]], *args: Any) -> Any:
        assert client.portal is not None
        return client.portal.call(fn, *args)

    return _run


@pytest.fixture(scope="session")
def login(client: TestClient) -> dict[str, Any]:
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
def auth(login: dict[str, Any]) -> Headers:
    return {"Authorization": f"Bearer {login['access_token']}"}


@pytest.fixture(scope="session")
def make_user(run: Run) -> Callable[[], Headers]:
    """Create a brand-new user directly in the database and return auth headers for it."""

    def _make() -> Headers:
        user_id = uuid.uuid4()

        async def _insert() -> None:
            async with SessionLocal() as db:
                db.add(User(id=user_id, email=f"{user_id}@example.com", password_hash="!"))
                await db.commit()

        run(_insert)
        return {"Authorization": f"Bearer {create_access_token(user_id)}"}

    return _make


@pytest.fixture
def user(make_user: Callable[[], Headers]) -> Headers:
    """A fresh user per test: no leftovers from other tests to account for."""
    return make_user()


@pytest.fixture
def other(make_user: Callable[[], Headers]) -> Headers:
    """A second, unrelated user, for cross-owner isolation checks."""
    return make_user()


@pytest.fixture(autouse=True)
def _clean_client_state(client: TestClient) -> Iterator[None]:
    auth_router._attempts.clear()  # the login limiter is per IP and every test is "testclient"
    client.cookies.clear()
    yield
    client.cookies.clear()
