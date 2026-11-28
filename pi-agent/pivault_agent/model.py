"""Shared vocabulary: the action allowlist, value types and the runner interface.

Nothing in this module executes anything. `runner.py` is the only implementation of `Runner`
that can spawn a process; `fake.py` is the one used in fake mode.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import NewType, Protocol

# A container name that has been checked, by set membership, against the configured allowlist.
# The only way to obtain one is `Config.resolve_container`.
ContainerName = NewType("ContainerName", str)

LOG_LINES_MIN = 1
LOG_LINES_MAX = 500
LOG_LINE_MAX_CHARS = 2000
MAX_BODY_BYTES = 4096
MAX_TARGET_CHARS = 64


class Action(StrEnum):
    """Every action the agent can perform. There is no other entry point."""

    RESTART_CONTAINER = "restart_container"
    RUN_BACKUP = "run_backup"
    SNAPRAID_SYNC = "snapraid_sync"
    REBOOT = "reboot"
    SHUTDOWN = "shutdown"


class JobKind(StrEnum):
    """Long-running background jobs. At most one runs at a time."""

    RUN_BACKUP = "run_backup"
    SNAPRAID_SYNC = "snapraid_sync"


class PowerAction(StrEnum):
    """Power actions; the value is the `systemctl` verb."""

    REBOOT = "reboot"
    SHUTDOWN = "poweroff"


class LogSource(StrEnum):
    """Non-container log names accepted by GET /logs/{name}."""

    BACKUP = "backup"
    SNAPRAID = "snapraid"
    AGENT = "agent"


class NotAllowlistedError(Exception):
    """A value that is not on the allowlist reached the runner. Always a bug in the caller."""


class JobStartError(Exception):
    """A background job could not be started (binary missing, log not writable, ...)."""


@dataclass(frozen=True)
class Result:
    """Outcome of one external command. `returncode` 127 = binary not found, 124 = timeout."""

    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass(frozen=True)
class SmartDevice:
    """A block device to query with smartctl. Comes from config or `smartctl --scan` only."""

    device: str
    dtype: str | None = None


class JobHandle(Protocol):
    """A started background job."""

    def wait(self, timeout: float | None) -> int | None:
        """Block until the job exits; return its exit code, or None if `timeout` elapsed."""
        ...

    def terminate(self) -> None:
        """Stop the job (used only when it exceeds its timeout)."""
        ...


class Runner(Protocol):
    """Everything the agent can ask the host to do. No method takes a command or a path."""

    def docker_ps(self) -> Result: ...

    def docker_logs(self, name: ContainerName, lines: int) -> Result: ...

    def docker_restart(self, name: ContainerName) -> Result: ...

    def journal_tail(self, lines: int) -> Result: ...

    def vcgencmd_get_throttled(self) -> Result: ...

    def tailscale_status(self) -> Result: ...

    def smartctl_scan(self) -> Result: ...

    def smartctl_info(self, device: SmartDevice) -> Result: ...

    def start_job(self, kind: JobKind) -> JobHandle: ...

    def power(self, action: PowerAction) -> Result: ...


def clamp_lines(lines: int) -> int:
    """Clamp a requested line count to the allowed range."""
    return max(LOG_LINES_MIN, min(LOG_LINES_MAX, int(lines)))
