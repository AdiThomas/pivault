"""Single-slot job manager: at most one backup/sync at a time, and power actions wait their turn."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Config
from .model import JobHandle, JobKind, PowerAction, Runner

log = logging.getLogger("pivault_agent.jobs")


class BusyError(Exception):
    """The request conflicts with a running job or a pending power action (HTTP 409)."""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def write_status_file(path: Path, status: str) -> None:
    """Atomically write {"last_run_at", "last_status"} (the shape the status readers expect)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps({"last_run_at": now_iso(), "last_status": status})
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(payload + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


class JobManager:
    def __init__(self, config: Config, runner: Runner, *, write_status: bool = True) -> None:
        self._config = config
        self._runner = runner
        self._write_status = write_status
        self._lock = threading.Lock()
        self._running: JobKind | None = None
        self._started_at: str | None = None
        self._power: PowerAction | None = None
        self._thread: threading.Thread | None = None
        self._timer: threading.Timer | None = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running.value if self._running else None,
                "started_at": self._started_at,
            }

    def start(self, kind: JobKind) -> None:
        """Start a job. Raises BusyError if one is running, JobStartError if it cannot start."""
        kind = JobKind(kind)
        with self._lock:
            if self._running is not None:
                raise BusyError(f"{self._running.value} is already running")
            if self._power is not None:
                raise BusyError(f"{self._power.name.lower()} is pending")
            handle = self._runner.start_job(kind)
            self._running = kind
            self._started_at = now_iso()
            self._thread = threading.Thread(
                target=self._watch, args=(kind, handle), name=f"job-{kind.value}", daemon=True
            )
            self._thread.start()
        log.info("job %s started", kind.value)

    def _timeout(self, kind: JobKind) -> float:
        if kind is JobKind.RUN_BACKUP:
            return self._config.backup_timeout_seconds
        return self._config.snapraid_timeout_seconds

    def _watch(self, kind: JobKind, handle: JobHandle) -> None:
        status = "failed"
        try:
            code = handle.wait(self._timeout(kind))
            if code is None:
                log.error("job %s exceeded its timeout; stopping it", kind.value)
                handle.terminate()
            else:
                status = "ok" if code == 0 else "failed"
                log.info("job %s finished with exit code %d", kind.value, code)
        except Exception:
            log.exception("job %s: watcher failed", kind.value)
        finally:
            # backup.sh maintains its own status file; the agent owns the snapraid one.
            if kind is JobKind.SNAPRAID_SYNC and self._write_status:
                try:
                    write_status_file(self._config.snapraid_status, status)
                except OSError:
                    log.exception("could not write %s", self._config.snapraid_status)
            with self._lock:
                self._running = None
                self._started_at = None

    def schedule_power(self, action: PowerAction) -> None:
        """Schedule a reboot/poweroff shortly, so the HTTP response gets out first."""
        action = PowerAction(action)
        with self._lock:
            if self._running is not None:
                raise BusyError(f"{self._running.value} is running")
            if self._power is not None:
                raise BusyError(f"{self._power.name.lower()} is already pending")
            self._power = action
            self._timer = threading.Timer(
                self._config.power_delay_seconds, self._do_power, args=(action,)
            )
            self._timer.daemon = True
            self._timer.start()
        log.warning("%s scheduled in %gs", action.name.lower(), self._config.power_delay_seconds)

    def _do_power(self, action: PowerAction) -> None:
        try:
            result = self._runner.power(action)
        except Exception:
            log.exception("%s failed", action.name.lower())
            result = None
        failed = result is None or not result.ok
        if result is not None and not result.ok:
            log.error("%s failed: %s", action.name.lower(), result.stderr.strip()[:200])
        # On success the host is going down, so the slot stays taken. It is released only if the
        # command failed, or in fake mode where nothing actually happens.
        if failed or self._config.fake:
            with self._lock:
                self._power = None

    def join(self, timeout: float = 5.0) -> None:
        """Wait for the current job watcher and power timer (used by tests and shutdown)."""
        thread, timer = self._thread, self._timer
        if thread is not None:
            thread.join(timeout)
        if timer is not None:
            timer.join(timeout)
