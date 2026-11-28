"""Pi control: read-only status for the app, and a short allowlist of host actions.

Every action attempt, whatever its outcome, writes an audit_log row. Reboot and shutdown also
need a confirm token: a 60-second JWT of type "pi_confirm" obtained by re-entering the password.
"""

import time
import uuid
from collections import defaultdict, deque
from enum import StrEnum
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import and_, or_, select

from app import audit
from app.audit import AuditLog
from app.deps import DB, CurrentUser
from app.pi_client import AgentResponse, AgentUnavailableError, PiClient, get_pi_client
from app.routers.assets import _decode_cursor, _encode_cursor
from app.schemas import (
    AuditOut,
    AuditPage,
    PiActionIn,
    PiActionOut,
    PiConfirmIn,
    PiConfirmOut,
    PiContainer,
    PiLogs,
    PiStatus,
)
from app.security import (
    CONFIRM_TOKEN_SECONDS,
    create_confirm_token,
    decode_confirm_token,
    verify_password,
)

router = APIRouter(prefix="/api/pi", tags=["pi"])
audit_router = APIRouter(prefix="/api/audit", tags=["pi"])

Client = Annotated[PiClient, Depends(get_pi_client)]


class PiAction(StrEnum):
    restart_container = "restart_container"
    run_backup = "run_backup"
    snapraid_sync = "snapraid_sync"
    reboot = "reboot"
    shutdown = "shutdown"


NEEDS_CONFIRM = {PiAction.reboot, PiAction.shutdown}
NEEDS_TARGET = {PiAction.restart_container}
# Agent refusals passed through as-is; anything else from the agent becomes 502.
PASSTHROUGH = {status.HTTP_404_NOT_FOUND, status.HTTP_409_CONFLICT, 422}


class SlidingWindowLimiter:
    """In-memory per-key limiter. The API is one process on one Pi, so this is enough."""

    def __init__(self, limit: int, window_s: float) -> None:
        self.limit, self.window_s = limit, window_s
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > self.window_s:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True

    def clear(self) -> None:
        self.hits.clear()


confirm_limiter = SlidingWindowLimiter(5, 300)
action_limiter = SlidingWindowLimiter(10, 60)
# jti -> expiry (unix time) of confirm tokens already spent: each one works exactly once.
_used_confirm_tokens: dict[str, float] = {}


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _unavailable(exc: AgentUnavailableError) -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))


def _bad_gateway(response: AgentResponse) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, f"Pi agent error: {response.detail}")


async def _agent_get(client: PiClient, path: str, params: dict[str, Any] | None = None) -> Any:
    try:
        response = await client.request("GET", path, params=params)
    except AgentUnavailableError as exc:
        raise _unavailable(exc) from exc
    if response.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(status.HTTP_404_NOT_FOUND, response.detail)
    if not response.ok:
        raise _bad_gateway(response)
    return response.body


def _spend_confirm_token(token: str | None, user_id: uuid.UUID) -> str | None:
    """None when the token is valid for this user (and marks it used), else the reason."""
    if not token:
        return "confirm_token required: re-enter your password via POST /api/pi/confirm"
    decoded = decode_confirm_token(token)
    if decoded is None:
        return "confirm_token invalid or expired"
    token_user, jti, exp = decoded
    if token_user != user_id:
        return "confirm_token belongs to another user"
    now = time.time()
    for old in [k for k, v in _used_confirm_tokens.items() if v < now]:
        del _used_confirm_tokens[old]
    if jti in _used_confirm_tokens:
        return "confirm_token already used"
    _used_confirm_tokens[jti] = exp
    return None


# ---------- read-only ----------


@router.get("/status", response_model=PiStatus)
async def pi_status(user: CurrentUser, client: Client) -> Any:
    return await _agent_get(client, "/status")


@router.get("/containers", response_model=list[PiContainer])
async def pi_containers(user: CurrentUser, client: Client) -> Any:
    return await _agent_get(client, "/containers")


@router.get("/logs/{name}", response_model=PiLogs)
async def pi_logs(
    user: CurrentUser,
    client: Client,
    name: Annotated[str, Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")],
    lines: Annotated[int, Query(ge=1, le=500)] = 100,
) -> Any:
    """Last `lines` lines of a container log or of `backup`, `snapraid` or `agent`."""
    return await _agent_get(client, f"/logs/{name}", {"lines": lines})


# ---------- confirm + actions ----------


@router.post("/confirm", response_model=PiConfirmOut)
async def pi_confirm(body: PiConfirmIn, request: Request, user: CurrentUser, db: DB) -> Any:
    """Re-enter the password to get a one-time token for reboot/shutdown, valid 60 s."""
    if not confirm_limiter.allow(str(user.id)):
        await audit.record(
            db, user_id=user.id, action="pi_confirm", outcome="rate_limited", ip=_ip(request)
        )
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many confirm attempts")
    if not verify_password(user.password_hash, body.password):
        await audit.record(
            db,
            user_id=user.id,
            action="pi_confirm",
            outcome="denied",
            detail="wrong password",
            ip=_ip(request),
        )
        # 403, not 401: the session is fine, only the re-entered password is wrong.
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Wrong password")
    await audit.record(
        db, user_id=user.id, action="pi_confirm", outcome="accepted", ip=_ip(request)
    )
    return PiConfirmOut(
        confirm_token=create_confirm_token(user.id), expires_in=CONFIRM_TOKEN_SECONDS
    )


_ACTION_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {"model": PiActionOut, "description": text}
    for code, text in {
        403: "Confirm token missing, invalid, used or for another user",
        404: "Agent does not know the action",
        409: "Agent busy (a job or power action is already running)",
        422: "Unknown action or bad target",
        429: "More than 10 actions in a minute",
        502: "Agent failed to perform the action",
        503: "Agent unreachable",
    }.items()
}


@router.post("/actions/{action}", response_model=PiActionOut, responses=_ACTION_RESPONSES)
async def pi_action(
    action: str,
    request: Request,
    user: CurrentUser,
    db: DB,
    client: Client,
    body: PiActionIn | None = None,
) -> Any:
    """Run one allowlisted host action. Every attempt is audited; the audit id comes back."""
    body = body or PiActionIn()
    target = body.target
    ip = _ip(request)

    async def finish(code: int, outcome: str, detail: str, accepted: bool = False) -> Any:
        entry = await audit.record(
            db,
            user_id=user.id,
            action=action,
            target=target,
            outcome=outcome,
            detail=detail,
            ip=ip,
        )
        payload = PiActionOut(accepted=accepted, detail=detail, audit_id=entry.id)
        if code == status.HTTP_200_OK:
            return payload
        return JSONResponse(payload.model_dump(mode="json"), status_code=code)

    if not action_limiter.allow(str(user.id)):
        return await finish(429, "rate_limited", "Too many actions, wait a minute")
    try:
        act = PiAction(action)
    except ValueError:
        return await finish(422, "rejected", "unknown action")
    if act in NEEDS_TARGET and not target:
        return await finish(422, "rejected", "target is required")
    if act not in NEEDS_TARGET and target is not None:
        return await finish(422, "rejected", "this action takes no target")
    if act in NEEDS_CONFIRM:
        reason = _spend_confirm_token(body.confirm_token, user.id)
        if reason is not None:
            return await finish(status.HTTP_403_FORBIDDEN, "denied", reason)

    try:
        response = await client.request(
            "POST", f"/actions/{act.value}", json_body={"target": target} if target else None
        )
    except AgentUnavailableError as exc:
        return await finish(503, "unavailable", str(exc))
    if response.ok:
        return await finish(200, "accepted", response.detail, accepted=True)
    code = response.status_code if response.status_code in PASSTHROUGH else 502
    return await finish(code, "rejected" if code != 502 else "failed", response.detail)


# ---------- audit ----------


@audit_router.get("", response_model=AuditPage)
async def list_audit(
    user: CurrentUser,
    db: DB,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AuditPage:
    """Your own audit entries, newest first."""
    q = select(AuditLog).where(AuditLog.user_id == user.id)
    if cursor:
        c_at, c_id = _decode_cursor(cursor)
        q = q.where(
            or_(
                AuditLog.created_at < c_at,
                and_(AuditLog.created_at == c_at, AuditLog.id < c_id),
            )
        )
    rows = list(
        await db.scalars(
            q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit + 1)
        )
    )
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = _encode_cursor(rows[-1].created_at, rows[-1].id)
    return AuditPage(items=[AuditOut.model_validate(r) for r in rows], next_cursor=next_cursor)
