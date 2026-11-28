"""runner.py in isolation: exact argv lists, defence in depth, how processes are spawned."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from conftest import SpawnLog

from pivault_agent import runner as runner_module
from pivault_agent.config import Config
from pivault_agent.model import (
    ContainerName,
    JobKind,
    JobStartError,
    NotAllowlistedError,
    PowerAction,
    SmartDevice,
)
from pivault_agent.runner import SystemRunner


def test_argv_builders_are_exact() -> None:
    name = ContainerName("pivault-api-1")
    assert runner_module.argv_docker_restart(name) == ["docker", "restart", "pivault-api-1"]
    assert runner_module.argv_docker_logs(name, 50) == [
        "docker",
        "logs",
        "--tail",
        "50",
        "pivault-api-1",
    ]
    assert runner_module.argv_docker_ps("pivault") == [
        "docker",
        "ps",
        "-a",
        "--format",
        "{{json .}}",
        "--filter",
        "label=com.docker.compose.project=pivault",
    ]
    assert runner_module.argv_journal_tail(20) == [
        "journalctl",
        "-u",
        "pivault-agent",
        "-n",
        "20",
        "--no-pager",
    ]
    assert runner_module.argv_snapraid_sync() == ["snapraid", "sync"]
    assert runner_module.argv_power(PowerAction.REBOOT) == ["systemctl", "reboot"]
    assert runner_module.argv_power(PowerAction.SHUTDOWN) == ["systemctl", "poweroff"]
    assert runner_module.argv_vcgencmd_get_throttled() == ["vcgencmd", "get_throttled"]
    assert runner_module.argv_tailscale_status() == ["tailscale", "status", "--json"]
    assert runner_module.argv_smartctl_scan() == ["smartctl", "--scan", "--json"]
    assert runner_module.argv_smartctl_info(SmartDevice("/dev/sda", "sat")) == [
        "smartctl",
        "--json",
        "-a",
        "-d",
        "sat",
        "/dev/sda",
    ]
    assert runner_module.argv_smartctl_info(SmartDevice("/dev/nvme0")) == [
        "smartctl",
        "--json",
        "-a",
        "/dev/nvme0",
    ]


@pytest.mark.parametrize("lines", [-5, 0, 501, 10**9])
def test_line_counts_are_clamped_in_the_argv(lines: int) -> None:
    expected = "1" if lines < 1 else "500"
    assert runner_module.argv_docker_logs(ContainerName("pivault-api-1"), lines)[3] == expected
    assert runner_module.argv_journal_tail(lines)[4] == expected


def test_system_runner_argv(cfg: Config, spawn: SpawnLog) -> None:
    runner = SystemRunner(cfg)
    name = ContainerName("pivault-worker-1")
    runner.docker_ps()
    runner.docker_logs(name, 7)
    runner.docker_restart(name)
    runner.journal_tail(9)
    runner.vcgencmd_get_throttled()
    runner.tailscale_status()
    runner.smartctl_scan()
    runner.smartctl_info(SmartDevice("/dev/sda", "sntl"))
    runner.power(PowerAction.REBOOT)
    runner.power(PowerAction.SHUTDOWN)
    assert spawn.run == [
        [
            "/usr/bin/docker",
            "ps",
            "-a",
            "--format",
            "{{json .}}",
            "--filter",
            "label=com.docker.compose.project=pivault",
        ],
        ["/usr/bin/docker", "logs", "--tail", "7", "pivault-worker-1"],
        ["/usr/bin/docker", "restart", "pivault-worker-1"],
        ["/usr/bin/journalctl", "-u", "pivault-agent", "-n", "9", "--no-pager"],
        ["/usr/bin/vcgencmd", "get_throttled"],
        ["/usr/bin/tailscale", "status", "--json"],
        ["/usr/bin/smartctl", "--scan", "--json"],
        ["/usr/bin/smartctl", "--json", "-a", "-d", "sntl", "/dev/sda"],
        ["/usr/bin/systemctl", "reboot"],
        ["/usr/bin/systemctl", "poweroff"],
    ]
    runner.start_job(JobKind.RUN_BACKUP)
    runner.start_job(JobKind.SNAPRAID_SYNC)
    assert spawn.popen == [[str(cfg.backup_script)], ["/usr/bin/snapraid", "sync"]]


def test_every_spawn_is_a_list_without_shell_and_with_a_timeout(
    cfg: Config, spawn: SpawnLog
) -> None:
    runner = SystemRunner(cfg)
    runner.docker_restart(ContainerName("pivault-api-1"))
    runner.power(PowerAction.REBOOT)
    runner.start_job(JobKind.SNAPRAID_SYNC)
    assert len(spawn.kwargs) == 3
    for argv, kwargs in zip(spawn.all, spawn.kwargs, strict=True):
        assert isinstance(argv, list)
        assert all(isinstance(arg, str) for arg in argv)
        assert argv[0].startswith("/")  # absolute path, resolved at call time
        assert not kwargs.get("shell", False)
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["env"]["PATH"] == runner_module.SAFE_PATH
    for kwargs in spawn.kwargs[:2]:
        assert kwargs["timeout"] > 0


@pytest.mark.parametrize(
    "name",
    ["pivault-api-1; rm -rf /", "../x", "", "--help", "pivault-api-1 --help", "pivault-api-1\n"],
)
def test_runner_itself_refuses_non_allowlisted_names(
    cfg: Config, spawn: SpawnLog, name: str
) -> None:
    """Even if a caller forgot to validate, the runner will not put the name in an argv."""
    runner = SystemRunner(cfg)
    forged = ContainerName(name)
    with pytest.raises(NotAllowlistedError):
        runner.docker_restart(forged)
    with pytest.raises(NotAllowlistedError):
        runner.docker_logs(forged, 10)
    assert spawn.all == []


@pytest.mark.parametrize(
    "device",
    [
        SmartDevice("/dev/sda; reboot"),
        SmartDevice("/dev/../etc/shadow"),
        SmartDevice("/etc/shadow"),
        SmartDevice("-h"),
        SmartDevice("/dev/sda", "-x"),
        SmartDevice("/dev/sda", "sat -x"),
    ],
)
def test_runner_refuses_odd_smart_devices(
    cfg: Config, spawn: SpawnLog, device: SmartDevice
) -> None:
    with pytest.raises(NotAllowlistedError):
        SystemRunner(cfg).smartctl_info(device)
    assert spawn.all == []


@pytest.mark.parametrize("bogus", ["exec", "rm", "", "halt"])
def test_enums_are_closed(cfg: Config, spawn: SpawnLog, bogus: str) -> None:
    runner = SystemRunner(cfg)
    with pytest.raises(ValueError, match="is not a valid"):
        runner.power(bogus)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="is not a valid"):
        runner.start_job(bogus)  # type: ignore[arg-type]
    assert spawn.all == []


def test_missing_binary_is_a_result_not_an_exception(cfg: Config, no_tools: object) -> None:
    runner = SystemRunner(cfg)
    result = runner.docker_ps()
    assert (result.returncode, result.ok) == (127, False)
    assert runner.power(PowerAction.REBOOT).returncode == 127
    with pytest.raises(JobStartError):
        runner.start_job(JobKind.SNAPRAID_SYNC)


def test_timeout_is_a_result(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(argv: list[str], **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(runner_module.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    monkeypatch.setattr(runner_module.subprocess, "run", slow)
    assert SystemRunner(cfg).tailscale_status().returncode == 124


def test_backup_script_must_exist_and_not_be_world_writable(
    cfg: Config, spawn: SpawnLog, tmp_path: Path
) -> None:
    cfg.backup_script.chmod(0o757)
    with pytest.raises(JobStartError, match="world-writable"):
        SystemRunner(cfg).start_job(JobKind.RUN_BACKUP)
    missing = replace(cfg, backup_script=tmp_path / "nope.sh")
    with pytest.raises(JobStartError, match="not found"):
        SystemRunner(missing).start_job(JobKind.RUN_BACKUP)
    assert spawn.all == []


def test_job_log_is_not_opened_through_a_symlink(
    cfg: Config, spawn: SpawnLog, tmp_path: Path
) -> None:
    victim = tmp_path / "victim"
    victim.write_text("untouched")
    cfg.snapraid_log.symlink_to(victim)
    with pytest.raises(JobStartError):
        SystemRunner(cfg).start_job(JobKind.SNAPRAID_SYNC)
    assert victim.read_text() == "untouched"
    assert spawn.all == []
