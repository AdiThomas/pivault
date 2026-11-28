"""The action endpoint: allowlist, validation, exact argv, busy rules, body limits."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import RecordingRunner, SpawnLog
from fastapi.testclient import TestClient

from pivault_agent.app import create_app
from pivault_agent.config import DEFAULT_CONTAINERS, Config
from pivault_agent.model import JobKind, PowerAction

BAD_TARGETS = [
    "pivault-api-1; rm -rf /",
    "../x",
    "",
    "pivault-api-1\n",
    "pivault-api-1\nreboot",
    "pivault-api-1 --help",
    "--help",
    "-f",
    "pivault-api-1 ",
    " pivault-api-1",
    "PIVAULT-API-1",
    "pivault-api-1\x00",
    "pivault-api-1​",  # zero-width space
    "pivault-api-１",  # fullwidth digit one
    "pіvault-api-1",  # Cyrillic i
    "pivault‐api-1",  # Unicode hyphen
    "$(reboot)",
    "`reboot`",
    "pivault-api-1|reboot",
    "pivault-api-1&&reboot",
    "/opt/pivault/scripts/backup.sh",
    "pivault-api-2",
    "some-other-container",
    "x" * 64,
    "x" * 65,
    "x" * 4000,
]


@pytest.mark.parametrize("target", BAD_TARGETS)
def test_restart_rejects_non_allowlisted_target(
    client: TestClient, rec: RecordingRunner, target: str
) -> None:
    response = client.post("/actions/restart_container", json={"target": target})
    assert response.status_code == 422
    assert response.json()["accepted"] is False
    assert rec.calls == []


def test_restart_rejects_10k_target(client: TestClient, rec: RecordingRunner) -> None:
    response = client.post("/actions/restart_container", json={"target": "a" * 10_000})
    assert response.status_code == 413  # over the 4 KiB body limit before it is even parsed
    assert response.json()["accepted"] is False
    assert rec.calls == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"target": None},
        {"target": ["pivault-api-1"]},
        {"target": {"name": "pivault-api-1"}},
        {"target": 1},
        {"target": True},
        {"target": "pivault-api-1", "command": "reboot"},
        {"target": "pivault-api-1", "args": ["--help"]},
        {"cmd": "docker restart pivault-api-1"},
        ["pivault-api-1"],
        "pivault-api-1",
    ],
)
def test_restart_rejects_malformed_bodies(
    client: TestClient, rec: RecordingRunner, body: object
) -> None:
    response = client.post("/actions/restart_container", json=body)
    assert response.status_code == 422
    assert response.json()["accepted"] is False
    assert rec.calls == []


def test_validation_errors_do_not_echo_input(client: TestClient) -> None:
    response = client.post("/actions/restart_container", json={"target": "y" * 100})
    assert response.status_code == 422
    assert response.json() == {"accepted": False, "detail": "invalid request"}


@pytest.mark.parametrize(
    "action",
    [
        "exec",
        "run",
        "shell",
        "Reboot",
        "reboot ",
        "restart_container;reboot",
        "snapraid_scrub",
        "docker",
        "..",
        "%2e%2e",
        "reboot%00",
    ],
)
def test_unknown_action_rejected(client: TestClient, rec: RecordingRunner, action: str) -> None:
    response = client.post(f"/actions/{action}", json={})
    assert response.status_code == 404
    assert rec.calls == []


def test_only_post_is_allowed_on_actions(client: TestClient, rec: RecordingRunner) -> None:
    for method in ("GET", "PUT", "DELETE", "PATCH"):
        assert client.request(method, "/actions/reboot").status_code == 405
    assert rec.calls == []


@pytest.mark.parametrize(
    "path",
    ["/", "/docs", "/redoc", "/openapi.json", "/exec", "/actions", "/actions/reboot/now", "/logs"],
)
def test_nothing_else_exists(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404
    assert client.post(path, json={}).status_code in {404, 405}


@pytest.mark.parametrize("action", ["run_backup", "snapraid_sync", "reboot", "shutdown"])
def test_targetless_actions_refuse_a_target(
    client: TestClient, rec: RecordingRunner, action: str
) -> None:
    response = client.post(f"/actions/{action}", json={"target": "pivault-api-1"})
    assert response.status_code == 422
    assert rec.calls == []


@pytest.mark.parametrize("name", DEFAULT_CONTAINERS)
def test_restart_allowlisted_container(client: TestClient, rec: RecordingRunner, name: str) -> None:
    response = client.post("/actions/restart_container", json={"target": name})
    assert response.status_code == 200
    assert response.json() == {"accepted": True, "detail": f"restarted {name}"}
    assert rec.calls == [("docker_restart", name)]


def test_restart_failure_is_reported(client: TestClient, rec: RecordingRunner) -> None:
    from pivault_agent.model import Result

    rec.outputs["docker_restart"] = Result(1, "", "Error: No such container\n")
    response = client.post("/actions/restart_container", json={"target": "pivault-api-1"})
    assert response.status_code == 502
    assert response.json() == {
        "accepted": False,
        "detail": "docker restart failed: Error: No such container",
    }


# --- busy rules -----------------------------------------------------------------------------


def test_second_concurrent_job_is_409(client: TestClient, rec: RecordingRunner) -> None:
    assert client.post("/actions/run_backup").status_code == 200
    assert client.get("/status").json()["job"]["running"] == "run_backup"
    for action in ("run_backup", "snapraid_sync"):
        response = client.post(f"/actions/{action}")
        assert response.status_code == 409
        assert response.json() == {"accepted": False, "detail": "run_backup is already running"}
    assert rec.named("start_job") == [("start_job", JobKind.RUN_BACKUP)]

    rec.jobs[0].done.set()
    client.app.state.jobs.join()  # type: ignore[attr-defined]
    assert client.get("/status").json()["job"] == {"running": None, "started_at": None}
    assert client.post("/actions/snapraid_sync").status_code == 200


@pytest.mark.parametrize("job", ["run_backup", "snapraid_sync"])
@pytest.mark.parametrize("power", ["reboot", "shutdown"])
def test_power_during_job_is_409(
    client: TestClient, rec: RecordingRunner, job: str, power: str
) -> None:
    assert client.post(f"/actions/{job}").status_code == 200
    response = client.post(f"/actions/{power}")
    assert response.status_code == 409
    assert response.json()["accepted"] is False
    rec.jobs[0].done.set()
    client.app.state.jobs.join()  # type: ignore[attr-defined]
    assert rec.named("power") == []


def test_power_is_delayed_then_runs_once(cfg: Config, rec: RecordingRunner) -> None:
    from dataclasses import replace

    app = create_app(replace(cfg, power_delay_seconds=0.3), rec)
    with TestClient(app) as client:
        response = client.post("/actions/reboot")
        assert response.status_code == 200
        assert response.json()["accepted"] is True
        assert rec.named("power") == []  # the response is out before anything happens
        # While a power action is pending nothing else may start.
        assert client.post("/actions/shutdown").status_code == 409
        assert client.post("/actions/run_backup").status_code == 409
        app.state.jobs.join()
    assert rec.named("power") == [("power", PowerAction.REBOOT)]
    assert rec.named("start_job") == []


def test_snapraid_status_file_written_when_sync_finishes(
    client: TestClient, cfg: Config, rec: RecordingRunner
) -> None:
    assert client.post("/actions/snapraid_sync").status_code == 200
    assert not cfg.snapraid_status.exists()
    rec.jobs[0].done.set()
    client.app.state.jobs.join()  # type: ignore[attr-defined]
    data = json.loads(cfg.snapraid_status.read_text())
    assert data["last_status"] == "ok"
    snap = client.get("/status").json()["snapraid"]
    assert snap == {"last_sync_at": data["last_run_at"], "last_status": "ok"}


def test_failed_sync_is_recorded_as_failed(
    client: TestClient, cfg: Config, rec: RecordingRunner
) -> None:
    rec.job_exit_code = 2
    client.post("/actions/snapraid_sync")
    rec.jobs[0].done.set()
    client.app.state.jobs.join()  # type: ignore[attr-defined]
    assert json.loads(cfg.snapraid_status.read_text())["last_status"] == "failed"


def test_backup_does_not_write_status_files(
    client: TestClient, cfg: Config, rec: RecordingRunner
) -> None:
    client.post("/actions/run_backup")
    rec.jobs[0].done.set()
    client.app.state.jobs.join()  # type: ignore[attr-defined]
    assert not cfg.backup_status.exists()
    assert not cfg.snapraid_status.exists()


# --- body limits ----------------------------------------------------------------------------


def test_oversized_body_rejected(client: TestClient, rec: RecordingRunner) -> None:
    body = json.dumps({"target": "pivault-api-1", "pad": "x" * 5000})
    response = client.post(
        "/actions/restart_container", content=body, headers={"content-type": "application/json"}
    )
    assert response.status_code == 413
    assert response.json() == {"accepted": False, "detail": "request body too large"}
    assert rec.calls == []


def test_oversized_chunked_body_rejected(client: TestClient, rec: RecordingRunner) -> None:
    def chunks() -> Iterator[bytes]:
        yield b'{"target": "pivault-api-1", "pad": "'
        for _ in range(8):
            yield b"x" * 1024
        yield b'"}'

    response = client.post(
        "/actions/restart_container",
        content=chunks(),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert rec.calls == []


def test_body_at_limit_is_parsed(client: TestClient, rec: RecordingRunner) -> None:
    body = b'{"target": "pivault-api-1"}'.ljust(4096)
    response = client.post(
        "/actions/restart_container", content=body, headers={"content-type": "application/json"}
    )
    assert response.status_code == 200
    body = body + b" "
    response = client.post(
        "/actions/restart_container", content=body, headers={"content-type": "application/json"}
    )
    assert response.status_code == 413


def test_invalid_json_rejected(client: TestClient, rec: RecordingRunner) -> None:
    response = client.post(
        "/actions/restart_container",
        content=b'{"target": "pivault-api-1"',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 422
    assert rec.calls == []


# --- end to end with the REAL runner: the exact argv for every allowed action ------------------


@pytest.fixture
def real_client(cfg: Config, spawn: SpawnLog) -> Iterator[TestClient]:
    app = create_app(cfg)  # real SystemRunner, subprocess patched by `spawn`
    with TestClient(app) as test_client:
        yield test_client
    app.state.jobs.join()


def _settle(client: TestClient) -> None:
    client.app.state.jobs.join()  # type: ignore[attr-defined]


@pytest.mark.parametrize("name", DEFAULT_CONTAINERS)
def test_argv_restart_container(real_client: TestClient, spawn: SpawnLog, name: str) -> None:
    assert real_client.post("/actions/restart_container", json={"target": name}).status_code == 200
    assert spawn.all == [["/usr/bin/docker", "restart", name]]


def test_argv_run_backup(real_client: TestClient, spawn: SpawnLog, cfg: Config) -> None:
    assert real_client.post("/actions/run_backup").status_code == 200
    _settle(real_client)
    assert spawn.all == [[str(cfg.backup_script)]]
    assert "pi-agent: starting run_backup" in cfg.backup_log.read_text()


def test_argv_snapraid_sync(real_client: TestClient, spawn: SpawnLog, cfg: Config) -> None:
    assert real_client.post("/actions/snapraid_sync").status_code == 200
    _settle(real_client)
    assert spawn.all == [["/usr/bin/snapraid", "sync"]]
    assert "pi-agent: starting snapraid_sync" in cfg.snapraid_log.read_text()
    assert json.loads(cfg.snapraid_status.read_text())["last_status"] == "ok"


def test_argv_reboot(real_client: TestClient, spawn: SpawnLog) -> None:
    assert real_client.post("/actions/reboot").status_code == 200
    _settle(real_client)
    assert spawn.all == [["/usr/bin/systemctl", "reboot"]]


def test_argv_shutdown(real_client: TestClient, spawn: SpawnLog) -> None:
    assert real_client.post("/actions/shutdown").status_code == 200
    _settle(real_client)
    assert spawn.all == [["/usr/bin/systemctl", "poweroff"]]


@pytest.mark.parametrize("target", BAD_TARGETS)
def test_real_runner_spawns_nothing_for_bad_targets(
    real_client: TestClient, spawn: SpawnLog, target: str
) -> None:
    response = real_client.post("/actions/restart_container", json={"target": target})
    assert response.status_code == 422
    assert spawn.all == []


def test_missing_tool_is_503_and_frees_the_slot(
    cfg: Config, no_tools: object, tmp_path: Path
) -> None:
    app = create_app(cfg)
    with TestClient(app) as client:
        response = client.post("/actions/snapraid_sync")
        assert response.status_code == 503
        assert response.json() == {"accepted": False, "detail": "snapraid is not installed"}
        assert client.get("/status").json()["job"]["running"] is None
        response = client.post("/actions/restart_container", json={"target": "pivault-api-1"})
        assert response.status_code == 502
        assert response.json()["accepted"] is False
