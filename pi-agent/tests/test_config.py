"""Configuration: defaults, TOML, env overrides, and refusal of dangerous values."""

from __future__ import annotations

from pathlib import Path

import pytest

from pivault_agent.config import (
    DEFAULT_CONTAINERS,
    DEFAULT_MOUNTS,
    Config,
    ConfigError,
    load_config,
)
from pivault_agent.model import SmartDevice


def _load(tmp_path: Path, toml: str = "", **env: str) -> Config:
    path = tmp_path / "agent.toml"
    path.write_text(toml)
    return load_config({"PIVAULT_AGENT_CONFIG": str(path), **env})


def test_defaults(tmp_path: Path) -> None:
    cfg = _load(tmp_path)
    assert cfg.socket_path == Path("/run/pivault-agent/agent.sock")
    assert cfg.containers == frozenset(DEFAULT_CONTAINERS)
    assert (
        cfg.mounts
        == DEFAULT_MOUNTS
        == ("/", "/mnt/disk1", "/mnt/disk2", "/mnt/parity1", "/mnt/storage")
    )
    assert cfg.compose_project == "pivault"
    assert cfg.backup_script == Path("/opt/pivault/scripts/backup.sh")
    assert cfg.backup_log == Path("/var/log/pivault-backup.log")
    assert cfg.snapraid_log == Path("/var/log/pivault-snapraid.log")
    assert cfg.backup_status == Path("/var/lib/pivault/backup-status.json")
    assert cfg.snapraid_status == Path("/var/lib/pivault/snapraid-status.json")
    assert cfg.smart_devices == ()
    assert cfg.smart_cache_seconds == 300
    assert cfg.power_delay_seconds == 3
    assert cfg.fake is False


def test_missing_default_file_is_fine_but_explicit_must_exist(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config({"PIVAULT_AGENT_CONFIG": str(tmp_path / "missing.toml")})


def test_toml_and_env_override(tmp_path: Path) -> None:
    toml = """
socket = "/run/x/a.sock"
socket_gid = 990
containers = ["pivault-api-1", "pivault-extra-1"]
mounts = ["/", "/mnt/disk1"]
smart_devices = ["/dev/sda", "/dev/sdb=sat"]
smart_cache_seconds = 60
power_delay_seconds = 5
[paths]
backup_script = "/opt/pivault/scripts/backup.sh"
snapraid_log = "/var/log/other.log"
"""
    cfg = _load(tmp_path, toml)
    assert cfg.socket_path == Path("/run/x/a.sock")
    assert cfg.socket_gid == 990
    assert cfg.containers == {"pivault-api-1", "pivault-extra-1"}
    assert cfg.mounts == ("/", "/mnt/disk1")
    assert cfg.smart_devices == (SmartDevice("/dev/sda"), SmartDevice("/dev/sdb", "sat"))
    assert cfg.smart_cache_seconds == 60
    assert cfg.snapraid_log == Path("/var/log/other.log")
    assert cfg.resolve_container("pivault-extra-1") == "pivault-extra-1"
    assert cfg.resolve_container("pivault-worker-1") is None

    cfg = _load(
        tmp_path,
        toml,
        PIVAULT_AGENT_SOCKET="/run/y/b.sock",
        PIVAULT_AGENT_SOCKET_GID="1234",
        PIVAULT_AGENT_CONTAINERS="pivault-api-1, pivault-caddy-1",
        PIVAULT_AGENT_MOUNTS="/,/mnt/storage",
        PIVAULT_AGENT_SMART_DEVICES="/dev/nvme0=nvme",
        PIVAULT_AGENT_FAKE="1",
    )
    assert cfg.socket_path == Path("/run/y/b.sock")
    assert cfg.socket_gid == 1234
    assert cfg.containers == {"pivault-api-1", "pivault-caddy-1"}
    assert cfg.mounts == ("/", "/mnt/storage")
    assert cfg.smart_devices == (SmartDevice("/dev/nvme0", "nvme"),)
    assert cfg.fake is True


@pytest.mark.parametrize(
    "toml",
    [
        'containers = ["--help"]',
        'containers = ["-f"]',
        'containers = ["a b"]',
        'containers = ["a;b"]',
        'containers = ["a\\nb"]',
        'containers = ["../x"]',
        'containers = ["backup"]',
        'containers = ["agent"]',
        "containers = []",
        'containers = "pivault-api-1"',
        'compose_project = "x --filter y"',
        'mounts = ["relative/path"]',
        'smart_devices = ["/dev/sda; reboot"]',
        'smart_devices = ["/etc/shadow"]',
        'smart_devices = ["/dev/sda=-x"]',
        'smart_devices = ["/dev/../etc/shadow"]',
        'socket = "relative.sock"',
        'socket_gid = "pivault"',
        "socket_gid = -1",
        'command = "rm -rf /"',
        "shell = true",
        "[paths]\nbackup_script = 'backup.sh'",
        "[paths]\nextra = '/x'",
        "this is not toml",
    ],
)
def test_bad_config_is_refused(tmp_path: Path, toml: str) -> None:
    with pytest.raises(ConfigError):
        _load(tmp_path, toml)


@pytest.mark.parametrize("gid", ["abc", "-1", "1 2", "١٢"])
def test_bad_gid_env_is_refused(tmp_path: Path, gid: str) -> None:
    with pytest.raises(ConfigError):
        _load(tmp_path, PIVAULT_AGENT_SOCKET_GID=gid)


def test_resolve_container_is_exact_membership() -> None:
    cfg = Config()
    assert cfg.resolve_container("pivault-api-1") == "pivault-api-1"
    for bad in (
        "pivault-api-1 ",
        "Pivault-api-1",
        "",
        None,
        1,
        ["pivault-api-1"],
        b"pivault-api-1",
    ):
        assert cfg.resolve_container(bad) is None
