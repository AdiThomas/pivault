"""HTTP surface: three read-only endpoints and one action endpoint. Nothing else exists.

No endpoint accepts a path, a command or free-form arguments. The only request values that
reach the runner are an allowlisted container name (set membership) and a clamped line count.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import psutil
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__, fake
from .config import Config
from .jobs import BusyError, JobManager
from .model import (
    MAX_BODY_BYTES,
    MAX_TARGET_CHARS,
    Action,
    JobKind,
    JobStartError,
    LogSource,
    PowerAction,
    Runner,
    clamp_lines,
)
from .status import SmartCache, collect_status, format_lines, parse_containers, tail_file

log = logging.getLogger("pivault_agent")

_JOB_ACTIONS: dict[Action, JobKind] = {
    Action.RUN_BACKUP: JobKind.RUN_BACKUP,
    Action.SNAPRAID_SYNC: JobKind.SNAPRAID_SYNC,
}
_POWER_ACTIONS: dict[Action, PowerAction] = {
    Action.REBOOT: PowerAction.REBOOT,
    Action.SHUTDOWN: PowerAction.SHUTDOWN,
}


class ActionBody(BaseModel):
    """The whole request vocabulary: an optional target, nothing else."""

    model_config = ConfigDict(extra="forbid")

    target: StrictStr | None = Field(default=None, max_length=MAX_TARGET_CHARS)


class BodyLimitMiddleware:
    """Reject request bodies over `max_bytes` (declared or streamed) before anything parses them."""

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None:
            if not declared.isdigit():
                await _plain_error(scope, send, 400, "invalid Content-Length")
                return
            if int(declared) > self.max_bytes:
                await _plain_error(scope, send, 413, "request body too large")
                return
        chunks: list[bytes] = []
        total = 0
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return  # client went away
            chunk = message.get("body", b"")
            total += len(chunk)
            if total > self.max_bytes:
                await _plain_error(scope, send, 413, "request body too large")
                return
            chunks.append(chunk)
            more = message.get("more_body", False)
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def _error_payload(path: str, detail: str) -> dict[str, Any]:
    if path.startswith("/actions/"):
        return {"accepted": False, "detail": detail}
    return {"detail": detail}


async def _plain_error(scope: Scope, send: Send, status: int, detail: str) -> None:
    body = json.dumps(_error_payload(scope.get("path", ""), detail)).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"connection", b"close"),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def _printable(value: object) -> str:
    """Bounded, escaped rendering of an untrusted value for the audit log."""
    return ascii(value)[:80]


def create_app(
    config: Config, runner: Runner | None = None, jobs: JobManager | None = None
) -> FastAPI:
    """Build the app. In fake mode the runner is always the FakeRunner."""
    active_runner: Runner
    if config.fake:
        active_runner = fake.FakeRunner(config)
    elif runner is not None:
        active_runner = runner
    else:
        from .runner import SystemRunner

        active_runner = SystemRunner(config)
    job_manager = jobs or JobManager(config, active_runner, write_status=not config.fake)
    smart = SmartCache(config, active_runner)
    psutil.cpu_percent(interval=None)  # prime: the first reading is meaningless

    # No /docs, /redoc or /openapi.json: anything that is not one of the four routes is a 404.
    app = FastAPI(
        title="pivault-agent", version=__version__, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.add_middleware(BodyLimitMiddleware, max_bytes=MAX_BODY_BYTES)
    app.state.config = config
    app.state.runner = active_runner
    app.state.jobs = job_manager

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, _exc: RequestValidationError) -> JSONResponse:
        # Never echo the offending input back.
        return JSONResponse(_error_payload(request.url.path, "invalid request"), status_code=422)

    def reject(action: str, status: int, detail: str, target: object = None) -> JSONResponse:
        log.warning(
            "action %s target=%s rejected (%d): %s",
            _printable(action),
            _printable(target),
            status,
            detail,
        )
        return JSONResponse({"accepted": False, "detail": detail}, status_code=status)

    def accept(action: Action, detail: str, target: str | None = None) -> JSONResponse:
        log.info("action %s target=%s accepted: %s", action.value, _printable(target), detail)
        return JSONResponse({"accepted": True, "detail": detail})

    @app.get("/status")
    def get_status() -> dict[str, Any]:
        job = job_manager.snapshot()
        if config.fake:
            return fake.fake_status(job)
        return collect_status(config, active_runner, smart, job)

    @app.get("/containers")
    def get_containers() -> list[dict[str, Any]]:
        return parse_containers(active_runner.docker_ps())

    @app.get("/logs/{name}")
    def get_logs(name: str, lines: int = 100) -> JSONResponse:
        count = clamp_lines(lines)
        out: list[str]
        if name == LogSource.BACKUP.value:
            path = config.backup_log
            out = fake.fake_file_log(name, count) if config.fake else tail_file(path, count)
        elif name == LogSource.SNAPRAID.value:
            path = config.snapraid_log
            out = fake.fake_file_log(name, count) if config.fake else tail_file(path, count)
        elif name == LogSource.AGENT.value:
            out = format_lines(active_runner.journal_tail(count).stdout, count)
        else:
            container = config.resolve_container(name)
            if container is None:
                return JSONResponse({"detail": "unknown log name"}, status_code=404)
            out = format_lines(active_runner.docker_logs(container, count).stdout, count)
        return JSONResponse({"name": name, "lines": out})

    @app.post("/actions/{action}")
    def post_action(action: str, body: ActionBody | None = None) -> JSONResponse:
        target = body.target if body is not None else None
        try:
            act = Action(action)
        except ValueError:
            return reject(action, 404, "unknown action", target)

        if act is Action.RESTART_CONTAINER:
            if target is None:
                return reject(action, 422, "target is required")
            container = config.resolve_container(target)
            if container is None:
                return reject(action, 422, "target is not an allowlisted container", target)
            result = active_runner.docker_restart(container)
            if not result.ok:
                reason = (result.stderr.strip().splitlines() or ["no output"])[-1][:200]
                return reject(action, 502, f"docker restart failed: {reason}", target)
            return accept(act, f"restarted {container}", container)

        if target is not None:
            return reject(action, 422, "this action takes no target", target)

        try:
            if act in _JOB_ACTIONS:
                job_manager.start(_JOB_ACTIONS[act])
                return accept(act, f"{act.value} started")
            job_manager.schedule_power(_POWER_ACTIONS[act])
            return accept(act, f"{act.value} in {config.power_delay_seconds:g} seconds")
        except BusyError as exc:
            return reject(action, 409, str(exc))
        except JobStartError as exc:
            return reject(action, 503, str(exc))

    return app
