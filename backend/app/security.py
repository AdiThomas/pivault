import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.config import get_settings

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def create_access_token(user_id: uuid.UUID) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=s.access_token_minutes),
    }
    return jwt.encode(payload, s.jwt_secret, algorithm="HS256")


def _decode(token: str, expected_type: str) -> dict[str, object] | None:
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if not isinstance(payload, dict) or payload.get("type") != expected_type:
        return None
    return payload


def _subject(payload: dict[str, object] | None) -> uuid.UUID | None:
    if payload is None:
        return None
    try:
        return uuid.UUID(str(payload.get("sub")))
    except ValueError:
        return None


def decode_access_token(token: str) -> uuid.UUID | None:
    return _subject(_decode(token, "access"))


CONFIRM_TOKEN_SECONDS = 60


def create_confirm_token(user_id: uuid.UUID) -> str:
    """Short-lived proof that the user just re-entered their password (reboot/shutdown)."""
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "type": "pi_confirm",
        "jti": secrets.token_urlsafe(16),
        "iat": now,
        "exp": now + timedelta(seconds=CONFIRM_TOKEN_SECONDS),
    }
    return jwt.encode(payload, get_settings().jwt_secret, algorithm="HS256")


def decode_confirm_token(token: str) -> tuple[uuid.UUID, str, float] | None:
    """Returns (user id, jti, exp as a unix timestamp) for a valid confirm token."""
    payload = _decode(token, "pi_confirm")
    user_id = _subject(payload)
    if payload is None or user_id is None:
        return None
    jti, exp = payload.get("jti"), payload.get("exp")
    if not isinstance(jti, str) or not isinstance(exp, int | float):
        return None
    return user_id, jti, float(exp)


def new_refresh_token() -> tuple[str, str]:
    """Returns (raw token for the client, sha256 hash to store)."""
    raw = secrets.token_urlsafe(48)
    return raw, hash_refresh_token(raw)


def hash_refresh_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
