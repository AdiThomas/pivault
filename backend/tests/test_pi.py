"""Pi control: status passthrough, confirm tokens, audited actions, rate limits, audit listing."""

import asyncio
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.main import app
from app.models import User
from app.pi_client import (
    AgentResponse,
    AgentUnavailableError,
    FakePiClient,
    SocketPiClient,
    get_pi_client,
)
from app.routers import pi as pi_router
from app.security import create_access_token, create_confirm_token, hash_password
from tests.conftest import Headers, Run

PASSWORD = "pi control password 123"


@pytest.fixture(autouse=True)
def _reset_pi_state() -> Iterator[None]:
    pi_router.confirm_limiter.clear()
    pi_router.action_limiter.clear()
    pi_router._used_confirm_tokens.clear()
    yield
    app.dependency_overrides.pop(get_pi_client, None)


@pytest.fixture
def make_pw_user(run: Run) -> Callable[[], tuple[uuid.UUID, Headers]]:
    def _make() -> tuple[uuid.UUID, Headers]:
        user_id = uuid.uuid4()

        async def _insert() -> None:
            async with SessionLocal() as db:
                db.add(
                    User(
                        id=user_id,
                        email=f"{user_id}@example.com",
                        password_hash=hash_password(PASSWORD),
                    )
                )
                await db.commit()

        run(_insert)
        return user_id, {"Authorization": f"Bearer {create_access_token(user_id)}"}

    return _make


@pytest.fixture
def pw_user(make_pw_user: Callable[[], tuple[uuid.UUID, Headers]]) -> tuple[uuid.UUID, Headers]:
    return make_pw_user()


def _confirm(client: TestClient, headers: Headers) -> str:
    r = client.post("/api/pi/confirm", headers=headers, json={"password": PASSWORD})
    assert r.status_code == 200, r.text
    assert r.json()["expires_in"] == 60
    return r.json()["confirm_token"]


def _audit(client: TestClient, headers: Headers, **params: Any) -> dict[str, Any]:
    r = client.get("/api/audit", headers=headers, params=params)
    assert r.status_code == 200, r.text
    return r.json()


# ---------- auth ----------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/pi/status"),
        ("GET", "/api/pi/containers"),
        ("GET", "/api/pi/logs/agent"),
        ("POST", "/api/pi/confirm"),
        ("POST", "/api/pi/actions/run_backup"),
        ("GET", "/api/audit"),
    ],
)
def test_requires_auth(client: TestClient, method: str, path: str) -> None:
    r = client.request(method, path, json={"password": "x"})
    assert r.status_code == 401
    r = client.request(method, path, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_confirm_token_is_not_an_access_token(client: TestClient, user: Headers) -> None:
    user_id = uuid.uuid4()
    token = create_confirm_token(user_id)
    r = client.get("/api/pi/status", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


# ---------- read-only ----------


def test_status_containers_logs(client: TestClient, user: Headers) -> None:
    status = client.get("/api/pi/status", headers=user)
    assert status.status_code == 200
    body = status.json()
    assert body["mem_total_bytes"] > body["mem_used_bytes"] > 0
    assert {d["mount"] for d in body["disks"]} >= {"/", "/mnt/storage"}
    assert body["job"] == {"running": None, "started_at": None}
    assert body["tailscale"]["online"] is True

    containers = client.get("/api/pi/containers", headers=user)
    assert containers.status_code == 200
    names = [c["name"] for c in containers.json()]
    assert "pivault-api-1" in names
    assert set(containers.json()[0]) == {"name", "state", "status", "image"}

    logs = client.get("/api/pi/logs/pivault-api-1", headers=user, params={"lines": 5})
    assert logs.status_code == 200
    assert logs.json()["name"] == "pivault-api-1" and len(logs.json()["lines"]) == 5
    assert client.get("/api/pi/logs/backup", headers=user).status_code == 200


def test_logs_validation(client: TestClient, user: Headers) -> None:
    for lines in (0, 501, -1):
        r = client.get("/api/pi/logs/agent", headers=user, params={"lines": lines})
        assert r.status_code == 422
    assert client.get("/api/pi/logs/agent?lines=500", headers=user).status_code == 200
    assert client.get("/api/pi/logs/nosuchcontainer", headers=user).status_code == 404
    assert client.get("/api/pi/logs/-rf", headers=user).status_code == 422


# ---------- confirm ----------


def test_confirm_wrong_password_and_rate_limit(
    client: TestClient, pw_user: tuple[uuid.UUID, Headers]
) -> None:
    _, headers = pw_user
    for _ in range(4):
        r = client.post("/api/pi/confirm", headers=headers, json={"password": "wrong"})
        assert r.status_code == 403
    _confirm(client, headers)  # 5th attempt in the window: still allowed
    r = client.post("/api/pi/confirm", headers=headers, json={"password": PASSWORD})
    assert r.status_code == 429
    entries = _audit(client, headers)["items"]
    outcomes = [e["outcome"] for e in entries if e["action"] == "pi_confirm"]
    assert outcomes == ["rate_limited", "accepted"] + ["denied"] * 4


def test_confirm_limit_is_per_user(
    client: TestClient, make_pw_user: Callable[[], tuple[uuid.UUID, Headers]]
) -> None:
    _, first = make_pw_user()
    _, second = make_pw_user()
    for _ in range(5):
        client.post("/api/pi/confirm", headers=first, json={"password": "wrong"})
    assert client.post("/api/pi/confirm", headers=first, json={"password": "x"}).status_code == 429
    _confirm(client, second)


# ---------- actions ----------


def test_simple_action_is_accepted_and_audited(client: TestClient, user: Headers) -> None:
    r = client.post("/api/pi/actions/run_backup", headers=user)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] is True and body["detail"] == "run_backup started"
    entry = _audit(client, user)["items"][0]
    assert entry["id"] == body["audit_id"]
    assert entry["action"] == "run_backup" and entry["outcome"] == "accepted"
    assert entry["ip"] == "testclient"

    r = client.post("/api/pi/actions/snapraid_sync", headers=user, json={})
    assert r.status_code == 200 and r.json()["accepted"] is True


def test_unknown_action_rejected_before_agent(client: TestClient, user: Headers) -> None:
    calls: list[str] = []

    class Spy(FakePiClient):
        async def request(self, method: str, path: str, **kw: Any) -> AgentResponse:
            calls.append(path)
            return await super().request(method, path, **kw)

    app.dependency_overrides[get_pi_client] = Spy
    r = client.post("/api/pi/actions/rm_rf", headers=user)
    assert r.status_code == 422
    assert r.json()["accepted"] is False and r.json()["detail"] == "unknown action"
    assert calls == []
    entry = _audit(client, user)["items"][0]
    assert entry["id"] == r.json()["audit_id"]
    assert (entry["action"], entry["outcome"]) == ("rm_rf", "rejected")


def test_restart_container_targets(client: TestClient, user: Headers) -> None:
    url = "/api/pi/actions/restart_container"
    assert client.post(url, headers=user).status_code == 422  # no target
    r = client.post(url, headers=user, json={"target": "evil; reboot"})
    assert r.status_code == 422  # the agent's allowlist refuses it
    assert r.json()["detail"] == "target is not an allowlisted container"
    r = client.post(url, headers=user, json={"target": "pivault-worker-1"})
    assert r.status_code == 200 and r.json()["detail"] == "restarted pivault-worker-1"
    r = client.post("/api/pi/actions/run_backup", headers=user, json={"target": "x"})
    assert r.status_code == 422 and r.json()["detail"] == "this action takes no target"
    r = client.post(url, headers=user, json={"target": "x" * 65})
    assert r.status_code == 422  # schema limit, before anything else
    entries = _audit(client, user)["items"]
    assert [e["outcome"] for e in entries] == ["rejected", "accepted", "rejected", "rejected"]
    assert entries[1]["target"] == "pivault-worker-1"


@pytest.mark.parametrize("action", ["reboot", "shutdown"])
def test_power_actions_need_a_fresh_confirm_token(
    client: TestClient,
    make_pw_user: Callable[[], tuple[uuid.UUID, Headers]],
    action: str,
) -> None:
    user_id, headers = make_pw_user()
    _, other_headers = make_pw_user()
    url = f"/api/pi/actions/{action}"

    r = client.post(url, headers=headers)
    assert r.status_code == 403 and "confirm_token required" in r.json()["detail"]

    # An access token is a JWT signed with the same key, but not a confirm token.
    access = headers["Authorization"].removeprefix("Bearer ")
    r = client.post(url, headers=headers, json={"confirm_token": access})
    assert r.status_code == 403 and r.json()["detail"] == "confirm_token invalid or expired"

    other_token = _confirm(client, other_headers)
    r = client.post(url, headers=headers, json={"confirm_token": other_token})
    assert r.status_code == 403 and r.json()["detail"] == "confirm_token belongs to another user"

    past = datetime.now(UTC) - timedelta(seconds=120)
    expired = jwt.encode(
        {"sub": str(user_id), "type": "pi_confirm", "jti": "x", "iat": past, "exp": past},
        get_settings().jwt_secret,
        algorithm="HS256",
    )
    r = client.post(url, headers=headers, json={"confirm_token": expired})
    assert r.status_code == 403 and r.json()["detail"] == "confirm_token invalid or expired"

    token = _confirm(client, headers)
    r = client.post(url, headers=headers, json={"confirm_token": token})
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] is True and r.json()["detail"] == f"{action} in 3 seconds"

    r = client.post(url, headers=headers, json={"confirm_token": token})
    assert r.status_code == 403 and r.json()["detail"] == "confirm_token already used"

    actions = [e for e in _audit(client, headers)["items"] if e["action"] == action]
    assert [e["outcome"] for e in actions] == ["denied", "accepted"] + ["denied"] * 4


def test_action_rate_limit(client: TestClient, user: Headers) -> None:
    for _ in range(10):
        assert client.post("/api/pi/actions/run_backup", headers=user).status_code == 200
    r = client.post("/api/pi/actions/run_backup", headers=user)
    assert r.status_code == 429 and r.json()["accepted"] is False
    assert _audit(client, user)["items"][0]["outcome"] == "rate_limited"


def test_agent_unreachable_gives_503(client: TestClient, user: Headers) -> None:
    missing = str(Path(tempfile.gettempdir()) / f"no-agent-{uuid.uuid4()}.sock")
    app.dependency_overrides[get_pi_client] = lambda: SocketPiClient(missing, timeout=1)
    r = client.get("/api/pi/status", headers=user)
    assert r.status_code == 503 and "not reachable" in r.json()["detail"]
    r = client.post("/api/pi/actions/run_backup", headers=user)
    assert r.status_code == 503 and r.json()["accepted"] is False
    assert _audit(client, user)["items"][0]["outcome"] == "unavailable"


def test_agent_errors_map_to_502_and_409(client: TestClient, user: Headers) -> None:
    class Broken:
        async def request(self, method: str, path: str, **kw: Any) -> AgentResponse:
            if path == "/actions/run_backup":
                return AgentResponse(409, {"accepted": False, "detail": "snapraid_sync running"})
            return AgentResponse(500, "boom")

    app.dependency_overrides[get_pi_client] = Broken
    r = client.get("/api/pi/containers", headers=user)
    assert r.status_code == 502 and "HTTP 500" in r.json()["detail"]
    r = client.post("/api/pi/actions/run_backup", headers=user)
    assert r.status_code == 409 and r.json()["detail"] == "snapraid_sync running"
    r = client.post("/api/pi/actions/snapraid_sync", headers=user)
    assert r.status_code == 502
    outcomes = [e["outcome"] for e in _audit(client, user)["items"]]
    assert outcomes == ["failed", "rejected"]


# ---------- audit listing ----------


def test_audit_is_owner_scoped_and_paginates(
    client: TestClient, user: Headers, other: Headers
) -> None:
    for _ in range(5):
        client.post("/api/pi/actions/run_backup", headers=user)
    client.post("/api/pi/actions/snapraid_sync", headers=other)

    first = _audit(client, user, limit=2)
    assert len(first["items"]) == 2 and first["next_cursor"]
    second = _audit(client, user, limit=2, cursor=first["next_cursor"])
    third = _audit(client, user, limit=2, cursor=second["next_cursor"])
    assert third["next_cursor"] is None
    ids = [e["id"] for page in (first, second, third) for e in page["items"]]
    assert len(ids) == len(set(ids)) == 5

    theirs = _audit(client, other)["items"]
    assert [e["action"] for e in theirs] == ["snapraid_sync"]
    assert not set(ids) & {e["id"] for e in theirs}

    assert client.get("/api/audit?cursor=garbage", headers=user).status_code == 400
    assert client.get("/api/audit?limit=0", headers=user).status_code == 422


# ---------- client ----------


def test_get_pi_client_follows_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(get_pi_client(), FakePiClient)
    monkeypatch.setattr(get_settings(), "agent_fake", False)
    real = get_pi_client()
    assert isinstance(real, SocketPiClient)
    assert real.socket_path == "/run/pivault-agent/agent.sock" and real.timeout == 10.0


def test_fake_client_unknown_route() -> None:
    response = asyncio.run(FakePiClient().request("DELETE", "/status"))
    assert response.status_code == 404 and response.detail == "Not Found"
    assert AgentResponse(500, ["x"]).detail == "agent answered HTTP 500"


@pytest.fixture(scope="module")
def agent_socket() -> Iterator[str]:
    """A stand-in agent served by uvicorn on a real Unix socket."""
    agent = FastAPI()

    @agent.get("/status")
    def status() -> dict[str, Any]:
        return {"cpu_percent": 1.0}

    @agent.get("/logs/{name}")
    def logs(name: str, lines: int) -> dict[str, Any]:
        return {"name": name, "lines": [str(i) for i in range(lines)]}

    @agent.post("/actions/{action}")
    def action(action: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"accepted": True, "detail": f"{action} {body}"}

    @agent.get("/garbage")
    def garbage() -> PlainTextResponse:
        return PlainTextResponse("not json")

    tmp = tempfile.mkdtemp(prefix="agent-")
    path = str(Path(tmp) / "agent.sock")
    server = uvicorn.Server(uvicorn.Config(agent, uds=path, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    yield path
    server.should_exit = True
    thread.join(timeout=5)


def test_socket_client_over_a_real_unix_socket(agent_socket: str) -> None:
    client = SocketPiClient(agent_socket)

    async def go() -> None:
        status = await client.request("GET", "/status")
        assert status.ok and status.body == {"cpu_percent": 1.0}
        logs = await client.request("GET", "/logs/agent", params={"lines": 3})
        assert logs.body == {"name": "agent", "lines": ["0", "1", "2"]}
        act = await client.request("POST", "/actions/run_backup", json_body={"target": "t"})
        assert act.body["detail"] == "run_backup {'target': 't'}"
        missing = await client.request("GET", "/nope")
        assert missing.status_code == 404 and missing.detail == "Not Found"
        with pytest.raises(AgentUnavailableError, match="not JSON"):
            await client.request("GET", "/garbage")

    asyncio.run(go())


def test_api_through_real_socket(client: TestClient, user: Headers, agent_socket: str) -> None:
    app.dependency_overrides[get_pi_client] = lambda: SocketPiClient(agent_socket)
    r = client.get("/api/pi/logs/agent?lines=2", headers=user)
    assert r.status_code == 200 and r.json() == {"name": "agent", "lines": ["0", "1"]}
