"""Configuration: built-in defaults < optional TOML file < environment. Never from requests."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .model import ContainerName, LogSource, SmartDevice

DEFAULT_CONFIG_PATH = Path("/etc/pivault/agent.toml")
DEFAULT_SOCKET = Path("/run/pivault-agent/agent.sock")
DEFAULT_CONTAINERS = (
    "pivault-api-1",
    "pivault-worker-1",
    "pivault-postgres-1",
    "pivault-redis-1",
    "pivault-caddy-1",
)
DEFAULT_MOUNTS = ("/", "/mnt/disk1", "/mnt/disk2", "/mnt/parity1", "/mnt/storage")

# Deliberately strict: a leading "-" (option injection), whitespace, "/" and anything
# non-ASCII can never be part of a value that ends up in an argv.
_CONTAINER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_PROJECT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_DEVICE_RE = re.compile(r"/dev/[A-Za-z0-9][A-Za-z0-9_/-]{0,63}")
_DTYPE_RE = re.compile(r"[a-z][a-z0-9]{0,23}")

_RESERVED_LOG_NAMES = frozenset(source.value for source in LogSource)

_TOP_KEYS = {
    "socket",
    "socket_gid",
    "containers",
    "compose_project",
    "mounts",
    "smart_devices",
    "smart_cache_seconds",
    "power_delay_seconds",
    "backup_timeout_seconds",
    "snapraid_timeout_seconds",
    "paths",
}
_PATH_KEYS = {
    "backup_script",
    "backup_log",
    "snapraid_log",
    "backup_status",
    "snapraid_status",
    "thermal_zone",
}


class ConfigError(Exception):
    """The configuration is invalid. The agent refuses to start."""


@dataclass(frozen=True)
class Config:
    socket_path: Path = DEFAULT_SOCKET
    socket_gid: int | None = None
    fake: bool = False
    containers: frozenset[str] = frozenset(DEFAULT_CONTAINERS)
    compose_project: str = "pivault"
    mounts: tuple[str, ...] = DEFAULT_MOUNTS
    # Empty means: auto-detect with `smartctl --scan --json`.
    smart_devices: tuple[SmartDevice, ...] = ()
    smart_cache_seconds: float = 300.0
    power_delay_seconds: float = 3.0
    backup_timeout_seconds: float = 12 * 3600.0
    snapraid_timeout_seconds: float = 24 * 3600.0
    backup_script: Path = Path("/opt/pivault/scripts/backup.sh")
    backup_log: Path = Path("/var/log/pivault-backup.log")
    snapraid_log: Path = Path("/var/log/pivault-snapraid.log")
    backup_status: Path = Path("/var/lib/pivault/backup-status.json")
    snapraid_status: Path = Path("/var/lib/pivault/snapraid-status.json")
    thermal_zone: Path = Path("/sys/class/thermal/thermal_zone0/temp")
    # Fake mode only: how long a pretend backup/sync "runs".
    fake_job_seconds: float = 5.0

    def __post_init__(self) -> None:
        _validate(self)

    def resolve_container(self, name: object) -> ContainerName | None:
        """Return `name` as a ContainerName iff it is exactly a member of the allowlist.

        Pure set membership: no stripping, no case folding, no Unicode normalisation.
        """
        if isinstance(name, str) and name in self.containers:
            return ContainerName(name)
        return None


def is_valid_smart_device(device: SmartDevice) -> bool:
    """True if a device/type pair is safe to place in a smartctl argv."""
    if not _DEVICE_RE.fullmatch(device.device) or ".." in device.device:
        return False
    return device.dtype is None or bool(_DTYPE_RE.fullmatch(device.dtype))


def _validate(cfg: Config) -> None:
    if not cfg.containers:
        raise ConfigError("containers: the allowlist must not be empty")
    for name in cfg.containers:
        if not isinstance(name, str) or not _CONTAINER_RE.fullmatch(name):
            raise ConfigError(f"containers: invalid container name {name!r}")
        if name in _RESERVED_LOG_NAMES:
            raise ConfigError(f"containers: {name!r} collides with a built-in log name")
    if not _PROJECT_RE.fullmatch(cfg.compose_project):
        raise ConfigError(f"compose_project: invalid value {cfg.compose_project!r}")
    for mount in cfg.mounts:
        if not isinstance(mount, str) or not mount.startswith("/"):
            raise ConfigError(f"mounts: {mount!r} is not an absolute path")
    for dev in cfg.smart_devices:
        if not is_valid_smart_device(dev):
            raise ConfigError(f"smart_devices: invalid entry {dev!r}")
    for key in sorted(_PATH_KEYS | {"socket_path"}):
        if not Path(getattr(cfg, key)).is_absolute():
            raise ConfigError(f"{key}: must be an absolute path")
    if cfg.socket_gid is not None and not 0 <= cfg.socket_gid < 2**31:
        raise ConfigError("socket_gid: out of range")
    for key in (
        "smart_cache_seconds",
        "power_delay_seconds",
        "backup_timeout_seconds",
        "snapraid_timeout_seconds",
    ):
        if getattr(cfg, key) < 0:
            raise ConfigError(f"{key}: must not be negative")


def _parse_smart_device(text: str) -> SmartDevice:
    """Parse "/dev/sda" or "/dev/sda=sat"."""
    device, sep, dtype = text.strip().partition("=")
    return SmartDevice(device=device, dtype=dtype if sep else None)


def _str_list(value: object, key: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{key}: expected a list of strings")
    return list(value)


def _number(value: object, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{key}: expected a number")
    return float(value)


def _from_toml(data: Mapping[str, Any]) -> dict[str, Any]:
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise ConfigError(f"unknown config key(s): {', '.join(sorted(unknown))}")
    out: dict[str, Any] = {}
    if "socket" in data:
        out["socket_path"] = Path(str(data["socket"]))
    if "socket_gid" in data:
        gid = data["socket_gid"]
        if isinstance(gid, bool) or not isinstance(gid, int):
            raise ConfigError("socket_gid: expected an integer")
        out["socket_gid"] = gid
    if "containers" in data:
        out["containers"] = frozenset(_str_list(data["containers"], "containers"))
    if "compose_project" in data:
        out["compose_project"] = str(data["compose_project"])
    if "mounts" in data:
        out["mounts"] = tuple(_str_list(data["mounts"], "mounts"))
    if "smart_devices" in data:
        items = _str_list(data["smart_devices"], "smart_devices")
        out["smart_devices"] = tuple(_parse_smart_device(v) for v in items)
    for key in (
        "smart_cache_seconds",
        "power_delay_seconds",
        "backup_timeout_seconds",
        "snapraid_timeout_seconds",
    ):
        if key in data:
            out[key] = _number(data[key], key)
    paths = data.get("paths", {})
    if not isinstance(paths, Mapping):
        raise ConfigError("paths: expected a table")
    unknown = set(paths) - _PATH_KEYS
    if unknown:
        raise ConfigError(f"unknown [paths] key(s): {', '.join(sorted(unknown))}")
    for key, value in paths.items():
        if not isinstance(value, str):
            raise ConfigError(f"paths.{key}: expected a string")
        out[key] = Path(value)
    return out


def _csv(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _from_env(env: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if env.get("PIVAULT_AGENT_SOCKET"):
        out["socket_path"] = Path(env["PIVAULT_AGENT_SOCKET"])
    gid = env.get("PIVAULT_AGENT_SOCKET_GID", "").strip()
    if gid:
        if not gid.isascii() or not gid.isdigit():
            raise ConfigError("PIVAULT_AGENT_SOCKET_GID: expected a numeric gid")
        out["socket_gid"] = int(gid)
    if "PIVAULT_AGENT_FAKE" in env:
        out["fake"] = env["PIVAULT_AGENT_FAKE"].strip().lower() in {"1", "true", "yes", "on"}
    if env.get("PIVAULT_AGENT_CONTAINERS"):
        out["containers"] = frozenset(_csv(env["PIVAULT_AGENT_CONTAINERS"]))
    if env.get("PIVAULT_AGENT_MOUNTS"):
        out["mounts"] = tuple(_csv(env["PIVAULT_AGENT_MOUNTS"]))
    if env.get("PIVAULT_AGENT_SMART_DEVICES"):
        devices = _csv(env["PIVAULT_AGENT_SMART_DEVICES"])
        out["smart_devices"] = tuple(_parse_smart_device(v) for v in devices)
    return out


def load_config(env: Mapping[str, str], config_path: Path | None = None) -> Config:
    """Build the configuration. An explicitly named config file must exist; the default may not."""
    explicit = config_path or (
        Path(env["PIVAULT_AGENT_CONFIG"]) if env.get("PIVAULT_AGENT_CONFIG") else None
    )
    path = explicit or DEFAULT_CONFIG_PATH
    values: dict[str, Any] = {}
    try:
        with path.open("rb") as fh:
            values.update(_from_toml(tomllib.load(fh)))
    except FileNotFoundError:
        if explicit is not None:
            raise ConfigError(f"config file not found: {path}") from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    values.update(_from_env(env))
    return replace(Config(), **values)
