from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pivault_agent import runner as runner_module
from pivault_agent.app import create_app
from pivault_agent.config import Config
from pivault_agent.model import ContainerName, JobKind, PowerAction, Result, SmartDevice


class ControlledJob:
    """A job that runs until the test releases it."""

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.done = threading.Event()
        self.terminated = False

    def wait(self, timeout: float | None) -> int | None:
        return self.exit_code if self.done.wait(timeout) else None

    def terminate(self) -> None:
        self.terminated = True
        self.done.set()


@dataclass
class RecordingRunner:
    """In-memory Runner: records every call, executes nothing."""

    calls: list[tuple[Any, ...]] = field(default_factory=list)
    outputs: dict[str, Result] = field(default_factory=dict)
    smart_outputs: dict[tuple[str, str | None], Result] = field(default_factory=dict)
    jobs: list[ControlledJob] = field(default_factory=list)
    job_exit_code: int = 0

    def _out(self, key: str) -> Result:
        return self.outputs.get(key, Result(127, "", "not installed"))

    def docker_ps(self) -> Result:
        self.calls.append(("docker_ps",))
        return self._out("docker_ps")

    def docker_logs(self, name: ContainerName, lines: int) -> Result:
        self.calls.append(("docker_logs", name, lines))
        return self._out("docker_logs")

    def docker_restart(self, name: ContainerName) -> Result:
        self.calls.append(("docker_restart", name))
        return self.outputs.get("docker_restart", Result(0, name + "\n"))

    def journal_tail(self, lines: int) -> Result:
        self.calls.append(("journal_tail", lines))
        return self._out("journal_tail")

    def vcgencmd_get_throttled(self) -> Result:
        self.calls.append(("vcgencmd",))
        return self._out("vcgencmd")

    def tailscale_status(self) -> Result:
        self.calls.append(("tailscale",))
        return self._out("tailscale")

    def smartctl_scan(self) -> Result:
        self.calls.append(("smartctl_scan",))
        return self._out("smartctl_scan")

    def smartctl_info(self, device: SmartDevice) -> Result:
        self.calls.append(("smartctl_info", device.device, device.dtype))
        return self.smart_outputs.get((device.device, device.dtype), Result(1, "{}"))

    def start_job(self, kind: JobKind) -> ControlledJob:
        self.calls.append(("start_job", kind))
        job = ControlledJob(self.job_exit_code)
        self.jobs.append(job)
        return job

    def power(self, action: PowerAction) -> Result:
        self.calls.append(("power", action))
        return Result(0)

    def named(self, name: str) -> list[tuple[Any, ...]]:
        return [call for call in self.calls if call[0] == name]

    @property
    def mutating_calls(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] in {"docker_restart", "start_job", "power"}]


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    script = tmp_path / "backup.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    return Config(
        socket_path=tmp_path / "run" / "agent.sock",
        power_delay_seconds=0.01,
        backup_script=script,
        backup_log=tmp_path / "backup.log",
        snapraid_log=tmp_path / "snapraid.log",
        backup_status=tmp_path / "state" / "backup-status.json",
        snapraid_status=tmp_path / "state" / "snapraid-status.json",
        thermal_zone=tmp_path / "no-such-thermal-zone",
    )


@pytest.fixture
def rec() -> Iterator[RecordingRunner]:
    runner = RecordingRunner()
    yield runner
    for job in runner.jobs:  # never leave a watcher thread blocked
        job.done.set()


@pytest.fixture
def client(cfg: Config, rec: RecordingRunner) -> Iterator[TestClient]:
    app = create_app(cfg, rec)
    with TestClient(app) as test_client:
        yield test_client
    app.state.jobs.join()


@dataclass
class SpawnLog:
    """What the (patched) subprocess module was asked to execute."""

    run: list[list[str]] = field(default_factory=list)
    popen: list[list[str]] = field(default_factory=list)
    kwargs: list[dict[str, Any]] = field(default_factory=list)

    @property
    def all(self) -> list[list[str]]:
        return self.run + self.popen


class _FakeCompleted:
    def __init__(self, stdout: bytes = b"") -> None:
        self.returncode = 0
        self.stdout = stdout
        self.stderr = b""


class _FakePopen:
    pid = 424242

    def wait(self, timeout: float | None = None) -> int:
        return 0


@pytest.fixture
def spawn(monkeypatch: pytest.MonkeyPatch) -> SpawnLog:
    """Patch runner.py's subprocess + PATH lookup so the REAL SystemRunner can be exercised.

    Every binary "exists" at /usr/bin/<name>; nothing is executed.
    """
    spawned = SpawnLog()

    def fake_which(name: str, path: str | None = None) -> str:
        assert path == runner_module.SAFE_PATH
        return f"/usr/bin/{name}"

    def fake_run(argv: list[str], **kwargs: Any) -> _FakeCompleted:
        spawned.run.append(argv)
        spawned.kwargs.append(kwargs)
        return _FakeCompleted()

    def fake_popen(argv: list[str], **kwargs: Any) -> _FakePopen:
        spawned.popen.append(argv)
        spawned.kwargs.append(kwargs)
        return _FakePopen()

    monkeypatch.setattr(runner_module.shutil, "which", fake_which)
    monkeypatch.setattr(runner_module.subprocess, "run", fake_run)
    monkeypatch.setattr(runner_module.subprocess, "Popen", fake_popen)
    return spawned


@pytest.fixture
def no_tools(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Make every external tool missing, and fail loudly if anything is spawned anyway."""

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a process was spawned although no tool is installed")

    monkeypatch.setattr(runner_module.shutil, "which", lambda name, path=None: None)
    monkeypatch.setattr(runner_module.subprocess, "run", boom)
    monkeypatch.setattr(runner_module.subprocess, "Popen", boom)
    return lambda: None
