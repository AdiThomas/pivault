import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select

from app.config import get_settings
from app.deps import DB, CurrentUser
from app.models import Device, RefreshToken, User
from app.schemas import LoginIn, RefreshIn, TokenPair, UserOut
from app.security import (
    create_access_token,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
)

router = APIRouter(prefix="/api", tags=["auth"])

# Simple in-memory limiter: 10 login attempts per IP per 5 minutes. Fine for one Pi.
_attempts: dict[str, deque[float]] = defaultdict(deque)
_WINDOW, _MAX = 300, 10


def _rate_limit(ip: str) -> None:
    now = time.monotonic()
    q = _attempts[ip]
    while q and now - q[0] > _WINDOW:
        q.popleft()
    if len(q) >= _MAX:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many login attempts")
    q.append(now)


async def _issue_tokens(db: DB, user: User, device_id=None) -> TokenPair:
    raw, hashed = new_refresh_token()
    expires = datetime.now(UTC) + timedelta(days=get_settings().refresh_token_days)
    db.add(RefreshToken(user_id=user.id, token_hash=hashed, expires_at=expires))
    await db.commit()
    return TokenPair(
        access_token=create_access_token(user.id), refresh_token=raw, device_id=device_id
    )


@router.post("/auth/login", response_model=TokenPair)
async def login(body: LoginIn, request: Request, db: DB) -> TokenPair:
    _rate_limit(request.client.host if request.client else "unknown")
    user = await db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not verify_password(user.password_hash, body.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong email or password")
    device_id = None
    if body.device_name:
        device = Device(user_id=user.id, name=body.device_name)
        db.add(device)
        await db.flush()
        device_id = device.id
    return await _issue_tokens(db, user, device_id)


@router.post("/auth/refresh", response_model=TokenPair)
async def refresh(body: RefreshIn, db: DB) -> TokenPair:
    token_hash = hash_refresh_token(body.refresh_token)
    token = await db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    now = datetime.now(UTC)
    expires = token.expires_at if token else None
    if expires is not None and expires.tzinfo is None:  # SQLite drops tzinfo
        expires = expires.replace(tzinfo=UTC)
    if token is None or token.revoked_at is not None or expires <= now:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    token.revoked_at = now  # rotation: every refresh token works exactly once
    user = await db.get(User, token.user_id)
    return await _issue_tokens(db, user)


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> User:
    return user
