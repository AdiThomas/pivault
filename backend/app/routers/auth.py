import time
import uuid
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import select

from app.config import get_settings
from app.deps import DB, CurrentUser
from app.models import Device, RefreshToken, User, as_utc, utcnow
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


REFRESH_COOKIE = "pivault_refresh"
_COOKIE_PATH = "/api/auth"  # the browser only ever sends it to login/refresh/logout


def _set_refresh_cookie(response: Response, raw: str) -> None:
    s = get_settings()
    response.set_cookie(
        REFRESH_COOKIE,
        raw,
        max_age=s.refresh_token_days * 86400,
        path=_COOKIE_PATH,
        httponly=True,  # scripts cannot read it, so XSS cannot steal the long-lived token
        secure=s.cookie_secure,
        samesite="strict",  # never sent on cross-site requests: no CSRF on refresh/logout
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=_COOKIE_PATH,
        httponly=True,
        secure=get_settings().cookie_secure,
        samesite="strict",
    )


async def _issue_tokens(
    db: DB,
    user: User,
    response: Response,
    *,
    use_cookie: bool,
    device_id: uuid.UUID | None = None,
) -> TokenPair:
    raw, hashed = new_refresh_token()
    expires = datetime.now(UTC) + timedelta(days=get_settings().refresh_token_days)
    db.add(RefreshToken(user_id=user.id, token_hash=hashed, expires_at=expires))
    await db.commit()
    if use_cookie:
        _set_refresh_cookie(response, raw)
        raw = ""  # cookie mode: the token never appears where page scripts can read it
    return TokenPair(
        access_token=create_access_token(user.id), refresh_token=raw, device_id=device_id
    )


def _presented_token(body: RefreshIn | None, request: Request) -> tuple[str | None, bool]:
    """The refresh token of this request and whether it came from the cookie.

    A token in the body wins (mobile); otherwise fall back to the web cookie.
    """
    if body is not None and body.refresh_token:
        return body.refresh_token, False
    cookie = request.cookies.get(REFRESH_COOKIE)
    return (cookie, True) if cookie else (None, False)


@router.post("/auth/login", response_model=TokenPair)
async def login(body: LoginIn, request: Request, response: Response, db: DB) -> TokenPair:
    _rate_limit(request.client.host if request.client else "unknown")
    user = await db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not verify_password(user.password_hash, body.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong email or password")
    device_id = None
    if body.device_name:
        # Same name = same phone: reuse its Device row, so after a reinstall or re-login the
        # photos it already backed up still count as present in /assets/check.
        device = await db.scalar(
            select(Device)
            .where(Device.user_id == user.id, Device.name == body.device_name)
            .order_by(Device.last_seen_at.desc(), Device.id)
            .limit(1)
        )
        if device is None:
            device = Device(user_id=user.id, name=body.device_name)
            db.add(device)
        device.last_seen_at = utcnow()
        await db.flush()
        device_id = device.id
    return await _issue_tokens(db, user, response, use_cookie=body.use_cookie, device_id=device_id)


@router.post("/auth/refresh", response_model=TokenPair)
async def refresh(
    request: Request, response: Response, db: DB, body: RefreshIn | None = None
) -> TokenPair:
    raw, from_cookie = _presented_token(body, request)
    token = None
    if raw:
        token = await db.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(raw))
        )
    now = datetime.now(UTC)
    if token is None or token.revoked_at is not None or as_utc(token.expires_at) <= now:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    user = await db.get(User, token.user_id)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid refresh token")
    token.revoked_at = now  # rotation: every refresh token works exactly once
    return await _issue_tokens(db, user, response, use_cookie=from_cookie)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request, response: Response, db: DB, body: RefreshIn | None = None
) -> None:
    """Revoke the presented refresh token (body or cookie) and clear the cookie.

    Needs no access token: holding the refresh token is the credential, and logout must work
    after the access token has expired. Unknown tokens get the same 204.
    """
    raw, _ = _presented_token(body, request)
    if raw:
        token = await db.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(raw))
        )
        if token is not None and token.revoked_at is None:
            token.revoked_at = datetime.now(UTC)
            await db.commit()
    _clear_refresh_cookie(response)


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> User:
    return user
