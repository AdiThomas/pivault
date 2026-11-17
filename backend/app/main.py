import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import select

from app.config import get_settings
from app.db import Base, SessionLocal, engine
from app.models import User
from app.routers import assets, auth, folders, system
from app.security import hash_password

log = logging.getLogger("pivault")


async def _bootstrap_admin() -> None:
    s = get_settings()
    if not (s.admin_email and s.admin_password):
        return
    async with SessionLocal() as db:
        email = s.admin_email.lower()
        if await db.scalar(select(User).where(User.email == email)) is None:
            db.add(User(email=email, password_hash=hash_password(s.admin_password)))
            await db.commit()
            log.info("created admin user %s", email)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    if s.jwt_secret == "change-me" or len(s.jwt_secret) < 32:
        raise RuntimeError(
            "PIVAULT_JWT_SECRET must be set to a random value of at least 32 characters "
            "(generate one with: openssl rand -hex 32)"
        )
    s.storage_root.mkdir(parents=True, exist_ok=True)
    # Starter shortcut: create tables directly. Switch to Alembic migrations in phase 2.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await _bootstrap_admin()

    app.state.arq = None
    if not s.process_inline:
        from arq import create_pool
        from arq.connections import RedisSettings

        app.state.arq = await create_pool(RedisSettings.from_dsn(s.redis_url))
    yield
    if app.state.arq is not None:
        await app.state.arq.close()


app = FastAPI(title="PiVault API", version="0.1.0", lifespan=lifespan)
app.include_router(system.router)
app.include_router(auth.router)
app.include_router(assets.router)
app.include_router(folders.router)
