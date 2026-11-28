"""Fake mode: static data, no-op actions, same validation."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from conftest import RecordingRunner
from fastapi.testclient import TestClient
from test_status import assert_status_shape

from pivault_agent import runner as runner_module
from pivault_agent.app import create_app
from pivault_agent.config import DEFAULT_CONTAINERS, Config
from pivault_agent.fake import FakeRunner


@pytest.fixture
def fake_client(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("fake mode must never spawn or look up a binary")

    monkeypatch.setattr(runner_module.subprocess, "run", boom)
    monkeypatch.setattr(runner_module.subprocess, "Popen", boom)
    monkeypatch.setattr(runner_module.shutil, "which", boom)
    config = replace(cfg, fake=True, fake_job_seconds=0.2, power_delay_seconds=0.01)
    app = create_app(config)
    with TestClient(app) as client:
        yield client
    app.state.jobs.join()


def test_fake_mode_ignores_an_injected_runner(cfg: Config, rec: RecordingRunner) -> None:
    app = create_app(replace(cfg, fake=True), rec)
    assert isinstance(app.state.runner, FakeRunner)


def test_fake_status(fake_client: TestClient) -> None:
    body = fake_client.get("/status").json()
    assert_status_shape(body)
    assert body["temp_c"] is not None
    assert body["throttled"] is not None
    assert len(body["disks"]) == 5
    assert len(body["smart"]) == 3
    assert body["tailscale"]["online"] is True


def test_fake_containers_and_logs(fake_client: TestClient) -> None:
    containers = fake_client.get("/containers").json()
    assert [c["name"] for c in containers] == sorted(DEFAULT_CONTAINERS)
    assert all(set(c) == {"name", "state", "status", "image"} for c in containers)
    for name in ("backup", "snapraid", "agent", "pivault-api-1"):
        body = fake_client.get(f"/logs/{name}?lines=5").json()
        assert body["name"] == name
        assert len(body["lines"]) == 5
    assert fake_client.get("/logs/nope").status_code == 404


def test_fake_actions_are_accepted_noops(fake_client: TestClient, cfg: Config) -> None:
    response = fake_client.post("/actions/restart_container", json={"target": "pivault-api-1"})
    assert response.json() == {"accepted": True, "detail": "restarted pivault-api-1"}
    for action in ("snapraid_sync", "run_backup", "reboot", "shutdown"):
        response = fake_client.post(f"/actions/{action}")
        assert response.status_code == 200, action
        assert response.json()["accepted"] is True
        fake_client.app.state.jobs.join()  # type: ignore[attr-defined]
    # Nothing was written to the "host".
    assert not cfg.snapraid_status.exists()
    assert not cfg.backup_log.exists()
    assert not cfg.snapraid_log.exists()


def test_fake_mode_keeps_the_same_rules(fake_client: TestClient) -> None:
    response = fake_client.post("/actions/restart_container", json={"target": "evil; rm -rf /"})
    assert response.status_code == 422
    assert fake_client.post("/actions/format_disk").status_code == 404
    assert fake_client.post("/actions/run_backup").status_code == 200
    assert fake_client.get("/status").json()["job"]["running"] == "run_backup"
    assert fake_client.post("/actions/snapraid_sync").status_code == 409
    assert fake_client.post("/actions/reboot").status_code == 409
