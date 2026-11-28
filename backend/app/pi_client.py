"""Client for the host control agent (pi-agent/), which listens on a Unix socket.

The agent's endpoints (GET /status, GET /containers, GET /logs/{name}?lines=,
POST /actions/{action} {target?}) and JSON shapes are defined in pi-agent/pivault_agent/app.py.
With PIVAULT_AGENT_FAKE=true an in-process fake answers instead, with static data in the same
shapes and the same validation errors, so tests and PC development need no agent.
"""

import json
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.config import get_settings

_GIB = 1024**3

# The agent's default container allowlist (pi-agent/pivault_agent/config.py).
FAKE_CONTAINERS = (
    "pivault-api-1",
    "pivault-caddy-1",
    "pivault-postgres-1",
    "pivault-redis-1",
    "pivault-worker-1",
)
FAKE_LOG_SOURCES = ("agent", "backup", "snapraid")
FAKE_POWER_DELAY_SECONDS = 3


class AgentUnavailableError(Exception):
    """The agent could not be reached (socket missing, refused, timed out, garbage reply)."""


@dataclass(frozen=True)
class AgentResponse:
    status_code: int
    body: Any

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def detail(self) -> str:
        if isinstance(self.body, dict) and isinstance(self.body.get("detail"), str):
            return self.body["detail"]
        return f"agent answered HTTP {self.status_code}"


class PiClient(Protocol):
    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> AgentResponse: ...


class SocketPiClient:
    """Talks HTTP to the agent over its Unix socket. A fresh connection per call keeps it
    independent of event loops and lets the agent restart without the API noticing."""

    def __init__(self, socket_path: str, timeout: float = 10.0) -> None:
        self.socket_path = socket_path
        self.timeout = timeout

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> AgentResponse:
        transport = httpx.AsyncHTTPTransport(uds=self.socket_path)
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://pivault-agent", timeout=self.timeout
            ) as client:
                response = await client.request(method, path, params=params, json=json_body)
        except (httpx.TransportError, OSError) as exc:
            raise AgentUnavailableError(
                f"Pi agent is not reachable at {self.socket_path}: {type(exc).__name__}"
            ) from exc
        try:
            body = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise AgentUnavailableError("Pi agent sent a reply that is not JSON") from exc
        return AgentResponse(response.status_code, body)


def _disk(mount: str, device: str, fstype: str, total_gib: int, used_gib: int) -> dict[str, Any]:
    return {
        "mount": mount,
        "device": device,
        "fstype": fstype,
        "total_bytes": total_gib * _GIB,
        "used_bytes": used_gib * _GIB,
    }


def _smart(
    device: str, model: str, temp_c: int, hours: int, percent_used: int | None
) -> dict[str, Any]:
    return {
        "device": device,
        "model": model,
        "health": "PASSED",
        "temp_c": temp_c,
        "power_on_hours": hours,
        "percent_used": percent_used,
    }


FAKE_STATUS: dict[str, Any] = {
    "cpu_percent": 7.5,
    "load_avg": [0.42, 0.36, 0.31],
    "mem_total_bytes": 8 * _GIB,
    "mem_used_bytes": 3 * _GIB,
    "temp_c": 48.3,
    "uptime_s": 345_600,
    "throttled": {"under_voltage": False, "throttled": False, "raw": "0x0"},
    "disks": [
        _disk("/", "/dev/mmcblk0p2", "ext4", 58, 9),
        _disk("/mnt/disk1", "/dev/sda1", "ext4", 1863, 640),
        _disk("/mnt/disk2", "/dev/sdb1", "ext4", 1863, 512),
        _disk("/mnt/parity1", "/dev/sdc1", "ext4", 1863, 655),
        _disk("/mnt/storage", "1:2", "fuse.mergerfs", 3726, 1152),
    ],
    "smart": [
        _smart("/dev/sda", "FAKE SSD 2TB", 34, 1210, 1),
        _smart("/dev/sdb", "FAKE SSD 2TB", 35, 1208, 1),
        _smart("/dev/sdc", "FAKE HDD 2TB", 31, 5321, None),
    ],
    "snapraid": {"last_sync_at": "2026-01-01T03:10:00+00:00", "last_status": "ok"},
    "backup": {"last_run_at": "2026-01-01T02:30:00+00:00", "last_status": "ok"},
    "tailscale": {"online": True, "hostname": "pivault", "ip": "100.64.0.10"},
    "job": {"running": None, "started_at": None},
}


def _fake_lines(source: str, lines: int) -> list[str]:
    count = min(max(1, lines), 40)
    return [
        f"2026-01-01T12:{i // 60:02d}:{i % 60:02d}Z {source}: fake log line {i + 1}"
        for i in range(count)
    ]


class FakePiClient:
    """In-process stand-in for the agent: static data, no-op actions, the agent's validation."""

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> AgentResponse:
        if method == "GET" and path == "/status":
            return AgentResponse(200, json.loads(json.dumps(FAKE_STATUS)))
        if method == "GET" and path == "/containers":
            return AgentResponse(
                200,
                [
                    {
                        "name": name,
                        "state": "running",
                        "status": "Up 3 days (healthy)",
                        "image": f"pivault/{name.removeprefix('pivault-').rsplit('-', 1)[0]}:dev",
                    }
                    for name in FAKE_CONTAINERS
                ],
            )
        if method == "GET" and path.startswith("/logs/"):
            name = path.removeprefix("/logs/")
            if name not in FAKE_CONTAINERS and name not in FAKE_LOG_SOURCES:
                return AgentResponse(404, {"detail": "unknown log name"})
            lines = int((params or {}).get("lines", 100))
            return AgentResponse(200, {"name": name, "lines": _fake_lines(name, lines)})
        if method == "POST" and path.startswith("/actions/"):
            return self._action(path.removeprefix("/actions/"), (json_body or {}).get("target"))
        return AgentResponse(404, {"detail": "Not Found"})

    @staticmethod
    def _action(action: str, target: str | None) -> AgentResponse:
        def reject(status: int, detail: str) -> AgentResponse:
            return AgentResponse(status, {"accepted": False, "detail": detail})

        if action == "restart_container":
            if target is None:
                return reject(422, "target is required")
            if target not in FAKE_CONTAINERS:
                return reject(422, "target is not an allowlisted container")
            return AgentResponse(200, {"accepted": True, "detail": f"restarted {target}"})
        if action not in ("run_backup", "snapraid_sync", "reboot", "shutdown"):
            return reject(404, "unknown action")
        if target is not None:
            return reject(422, "this action takes no target")
        if action in ("reboot", "shutdown"):
            detail = f"{action} in {FAKE_POWER_DELAY_SECONDS} seconds"
        else:
            detail = f"{action} started"
        return AgentResponse(200, {"accepted": True, "detail": detail})


def get_pi_client() -> PiClient:
    """FastAPI dependency: the fake or the socket client, per PIVAULT_AGENT_FAKE."""
    s = get_settings()
    if s.agent_fake:
        return FakePiClient()
    return SocketPiClient(s.agent_socket, s.agent_timeout_seconds)
