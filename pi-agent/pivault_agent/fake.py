"""Fake mode (PIVAULT_AGENT_FAKE=1): plausible static data and no-op actions, for development.

Nothing in this module touches the host. Validation (allowlist, clamping, busy rules) is the
same code as in real mode, so clients can be developed against realistic behaviour.
"""

from __future__ import annotations

import json
import threading
from typing import Any

from .config import Config
from .model import (
    ContainerName,
    JobHandle,
    JobKind,
    NotAllowlistedError,
    PowerAction,
    Result,
    SmartDevice,
    clamp_lines,
)

_GIB = 1024**3


class FakeJob:
    """Pretends to run for a few seconds, then succeeds."""

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._stop = threading.Event()

    def wait(self, timeout: float | None) -> int | None:
        limit = self._seconds if timeout is None else min(self._seconds, timeout)
        self._stop.wait(limit)
        return 0

    def terminate(self) -> None:
        self._stop.set()


class FakeRunner:
    """A `Runner` that never executes anything."""

    def __init__(self, config: Config) -> None:
        self._config = config

    def _checked(self, name: str) -> ContainerName:
        checked = self._config.resolve_container(name)
        if checked is None:
            raise NotAllowlistedError("container is not on the allowlist")
        return checked

    def docker_ps(self) -> Result:
        rows = [
            {
                "Names": name,
                "State": "running",
                "Status": "Up 3 days (healthy)",
                "Image": f"pivault/{name.removeprefix('pivault-').rsplit('-', 1)[0]}:dev",
            }
            for name in sorted(self._config.containers)
        ]
        return Result(0, "\n".join(json.dumps(row) for row in rows) + "\n")

    def docker_logs(self, name: ContainerName, lines: int) -> Result:
        return Result(0, _fake_log(self._checked(name), lines))

    def docker_restart(self, name: ContainerName) -> Result:
        return Result(0, self._checked(name) + "\n")

    def journal_tail(self, lines: int) -> Result:
        return Result(0, _fake_log("pivault-agent", lines))

    def vcgencmd_get_throttled(self) -> Result:
        return Result(0, "throttled=0x0\n")

    def tailscale_status(self) -> Result:
        return Result(0, "{}")

    def smartctl_scan(self) -> Result:
        return Result(0, '{"devices": []}')

    def smartctl_info(self, device: SmartDevice) -> Result:
        return Result(0, "{}")

    def start_job(self, kind: JobKind) -> JobHandle:
        JobKind(kind)
        return FakeJob(self._config.fake_job_seconds)

    def power(self, action: PowerAction) -> Result:
        PowerAction(action)
        return Result(0)


def _fake_log(source: str, lines: int) -> str:
    count = min(clamp_lines(lines), 40)
    return "".join(
        f"2026-01-01T12:{i // 60:02d}:{i % 60:02d}Z {source}: fake log line {i + 1}\n"
        for i in range(count)
    )


def fake_file_log(source: str, lines: int) -> list[str]:
    return _fake_log(source, lines).splitlines()


def fake_status(job: dict[str, Any]) -> dict[str, Any]:
    """Static but plausible /status payload for a Pi 5 with two data disks and one parity disk."""
    return {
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
        "job": job,
    }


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
