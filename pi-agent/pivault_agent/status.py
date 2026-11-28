"""Read-only collectors and parsers. Nothing here spawns a process; it all goes through a Runner.

Every collector tolerates a missing tool, a missing file or malformed output and degrades to
null / "unknown" instead of failing the request.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil

from .config import Config, is_valid_smart_device
from .model import LOG_LINE_MAX_CHARS, Result, Runner, SmartDevice, clamp_lines

_STATUS_VALUES = frozenset({"ok", "failed", "running"})
_STATUS_FILE_MAX_BYTES = 64 * 1024
_TAIL_MAX_BYTES = 1024 * 1024
_MAX_SMART_DEVICES = 16
# Fallback smartctl device types for USB bridges: NVMe (SNTL) first, then SATA.
_SMART_FALLBACK_TYPES = ("sntl", "sat")


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value)


def _str_or_none(value: object, max_len: int = 128) -> str | None:
    return value[:max_len] if isinstance(value, str) and value else None


# --- small host probes -----------------------------------------------------------------------


def read_temp_c(path: Path) -> float | None:
    """SoC temperature in degrees C from a thermal zone file (millidegrees), or None."""
    try:
        return round(int(path.read_text(encoding="ascii").strip()) / 1000.0, 1)
    except (OSError, ValueError):
        return None


def parse_throttled(result: Result) -> dict[str, Any] | None:
    """Parse `vcgencmd get_throttled` ("throttled=0x50005"). Bit 0 = under-voltage now,
    bit 2 = throttled now; the 0x10000+ bits (has-occurred-since-boot) stay visible in `raw`."""
    if not result.ok:
        return None
    _, sep, value = result.stdout.strip().partition("=")
    if not sep:
        return None
    try:
        bits = int(value.strip(), 16)
    except ValueError:
        return None
    return {"under_voltage": bool(bits & 0x1), "throttled": bool(bits & 0x4), "raw": hex(bits)}


def disk_info(mounts: tuple[str, ...]) -> list[dict[str, Any]]:
    """Usage for each configured mount point that is actually mounted."""
    try:
        partitions = {p.mountpoint: p for p in psutil.disk_partitions(all=True)}
    except (OSError, psutil.Error):
        partitions = {}
    disks: list[dict[str, Any]] = []
    for mount in mounts:
        part = partitions.get(mount)
        if part is None:
            continue
        try:
            usage = psutil.disk_usage(mount)
        except OSError:
            continue
        disks.append(
            {
                "mount": mount,
                "device": part.device,
                "fstype": part.fstype,
                "total_bytes": usage.total,
                "used_bytes": usage.used,
            }
        )
    return disks


def read_status_file(path: Path) -> tuple[str | None, str | None]:
    """Read {"last_run_at": ISO8601, "last_status": "ok"|"failed"|"running"} -> (at, status)."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(_STATUS_FILE_MAX_BYTES + 1)
    except OSError:
        return None, None
    if len(raw) > _STATUS_FILE_MAX_BYTES:
        return None, None
    data = _json_object(raw.decode("utf-8", "replace"))
    if data is None:
        return None, None
    status = data.get("last_status")
    return (
        _str_or_none(data.get("last_run_at"), 64),
        status if isinstance(status, str) and status in _STATUS_VALUES else None,
    )


def parse_tailscale(result: Result) -> dict[str, Any]:
    """Parse `tailscale status --json`."""
    offline: dict[str, Any] = {"online": False, "hostname": None, "ip": None}
    data = _json_object(result.stdout) if result.ok else None
    if data is None:
        return offline
    me = data.get("Self")
    if not isinstance(me, dict):
        return offline
    ips = me.get("TailscaleIPs")
    ip = ips[0] if isinstance(ips, list) and ips and isinstance(ips[0], str) else None
    return {
        "online": data.get("BackendState") == "Running" and me.get("Online") is True,
        "hostname": _str_or_none(me.get("HostName")),
        "ip": _str_or_none(ip, 64),
    }


def parse_containers(result: Result) -> list[dict[str, Any]]:
    """Parse the JSON-lines output of `docker ps --format '{{json .}}'`."""
    if not result.ok:
        return []
    containers: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        row = _json_object(line)
        if row is None:
            continue
        containers.append(
            {
                "name": str(row.get("Names", ""))[:128],
                "state": str(row.get("State", ""))[:64],
                "status": str(row.get("Status", ""))[:128],
                "image": str(row.get("Image", ""))[:256],
            }
        )
    return sorted(containers, key=lambda c: c["name"])


# --- logs ----------------------------------------------------------------------------------------


def format_lines(text: str, lines: int) -> list[str]:
    """Last `lines` lines (clamped), each truncated to LOG_LINE_MAX_CHARS."""
    wanted = clamp_lines(lines)
    return [line[:LOG_LINE_MAX_CHARS] for line in text.splitlines()[-wanted:]]


def tail_file(path: Path, lines: int) -> list[str]:
    """Tail a log file without reading more than the last 1 MiB. Missing file -> []."""
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, 2)
            start = max(0, size - _TAIL_MAX_BYTES)
            fh.seek(start)
            raw = fh.read(_TAIL_MAX_BYTES)
    except OSError:
        return []
    if start > 0:
        # We probably landed mid-line: drop the partial first line.
        _, _, raw = raw.partition(b"\n")
    return format_lines(raw.decode("utf-8", "replace"), lines)


# --- SMART ---------------------------------------------------------------------------------------


def parse_scan(result: Result) -> list[SmartDevice]:
    """Devices reported by `smartctl --scan --json`, with the type smartctl suggests."""
    data = _json_object(result.stdout)
    if data is None or not isinstance(data.get("devices"), list):
        return []
    found: list[SmartDevice] = []
    for item in data["devices"]:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        dtype = item.get("type")
        device = SmartDevice(item["name"], dtype if isinstance(dtype, str) else None)
        if not is_valid_smart_device(device):
            device = SmartDevice(item["name"], None)
        if is_valid_smart_device(device) and device not in found:
            found.append(device)
    return found[:_MAX_SMART_DEVICES]


def parse_smart(device: str, data: dict[str, Any] | None) -> dict[str, Any]:
    """Reduce `smartctl --json -a` output to the summary the app shows."""
    data = data or {}
    passed = (
        (data.get("smart_status") or {}).get("passed") if _is_dict(data, "smart_status") else None
    )
    health = "PASSED" if passed is True else "FAILED" if passed is False else "unknown"
    temp = data["temperature"].get("current") if _is_dict(data, "temperature") else None
    hours = data["power_on_time"].get("hours") if _is_dict(data, "power_on_time") else None
    nvme_key = "nvme_smart_health_information_log"
    used = data[nvme_key].get("percentage_used") if _is_dict(data, nvme_key) else None
    return {
        "device": device,
        "model": _str_or_none(data.get("model_name")) or _str_or_none(data.get("scsi_model_name")),
        "health": health,
        "temp_c": _int_or_none(temp),
        "power_on_hours": _int_or_none(hours),
        "percent_used": _int_or_none(used),
    }


def _is_dict(data: dict[str, Any], key: str) -> bool:
    return isinstance(data.get(key), dict)


def query_smart(runner: Runner, device: SmartDevice) -> dict[str, Any]:
    """Query one device: the suggested type first, then the USB-bridge fallbacks."""
    candidates: list[str | None] = [device.dtype]
    candidates += [t for t in _SMART_FALLBACK_TYPES if t != device.dtype]
    best = parse_smart(device.device, None)
    for dtype in candidates:
        # smartctl's exit status is a bit mask; non-zero still usually comes with usable JSON.
        result = runner.smartctl_info(SmartDevice(device.device, dtype))
        summary = parse_smart(device.device, _json_object(result.stdout))
        if summary["health"] != "unknown":
            return summary
        if best["model"] is None:
            best = summary
    return best


def collect_smart(config: Config, runner: Runner) -> list[dict[str, Any]]:
    devices = list(config.smart_devices) or parse_scan(runner.smartctl_scan())
    out: list[dict[str, Any]] = []
    for device in devices:
        try:
            out.append(query_smart(runner, device))
        except Exception:  # SMART must never break /status
            out.append(parse_smart(device.device, None))
    return out


class SmartCache:
    """SMART is slow and wakes disks: query at most once per `ttl` seconds."""

    def __init__(
        self,
        config: Config,
        runner: Runner,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._runner = runner
        self._clock = clock
        self._lock = threading.Lock()
        self._at: float | None = None
        self._data: list[dict[str, Any]] = []

    def get(self) -> list[dict[str, Any]]:
        with self._lock:
            now = self._clock()
            if self._at is None or now - self._at >= self._config.smart_cache_seconds:
                try:
                    self._data = collect_smart(self._config, self._runner)
                except Exception:  # SMART must never break /status
                    self._data = []
                self._at = now
            return [dict(item) for item in self._data]


# --- /status -------------------------------------------------------------------------------------


def collect_status(
    config: Config, runner: Runner, smart: SmartCache, job: dict[str, Any]
) -> dict[str, Any]:
    mem = psutil.virtual_memory()
    try:
        load = [round(float(x), 2) for x in psutil.getloadavg()]
    except OSError:
        load = [0.0, 0.0, 0.0]
    sync_at, sync_status = read_status_file(config.snapraid_status)
    backup_at, backup_status = read_status_file(config.backup_status)
    return {
        "cpu_percent": float(psutil.cpu_percent(interval=None)),
        "load_avg": load,
        "mem_total_bytes": int(mem.total),
        "mem_used_bytes": int(mem.total - mem.available),
        "temp_c": read_temp_c(config.thermal_zone),
        "uptime_s": max(0, int(time.time() - psutil.boot_time())),
        "throttled": parse_throttled(runner.vcgencmd_get_throttled()),
        "disks": disk_info(config.mounts),
        "smart": smart.get(),
        "snapraid": {"last_sync_at": sync_at, "last_status": sync_status},
        "backup": {"last_run_at": backup_at, "last_status": backup_status},
        "tailscale": parse_tailscale(runner.tailscale_status()),
        "job": job,
    }
