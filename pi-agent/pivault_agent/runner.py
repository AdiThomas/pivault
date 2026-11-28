"""The ONLY module in this package that may spawn a process.

Audit rules (enforced by tests/test_static.py):
  * no other module imports `subprocess` (or os.system/os.popen/os.exec*/os.spawn*);
  * nothing uses `shell=True`;
  * every argv is a fixed list built by one of the `argv_*` functions below.

The only request-derived values that can ever appear in an argv are
  * a container name that is a member of the configured allowlist (re-checked here), and
  * a line count that has been clamped to 1..500 and formatted with str(int).
Everything else is a literal or comes from the root-owned configuration.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess  # noqa: S404 - this module is the single, audited place that spawns processes
from datetime import UTC, datetime

from .config import Config, is_valid_smart_device
from .model import (
    ContainerName,
    JobHandle,
    JobKind,
    JobStartError,
    NotAllowlistedError,
    PowerAction,
    Result,
    SmartDevice,
    clamp_lines,
)

# Binaries are looked up at call time on this fixed PATH, never on the inherited one.
SAFE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
AGENT_UNIT = "pivault-agent"
MAX_OUTPUT_CHARS = 4 * 1024 * 1024

RC_NOT_FOUND = 127
RC_TIMEOUT = 124
RC_OS_ERROR = 126

T_QUICK = 5.0
T_DOCKER = 15.0
T_SMART = 20.0
T_RESTART = 90.0
T_POWER = 30.0


# --- argv builders: pure functions, argv[0] is a bare tool name resolved later ---------------


def argv_docker_ps(project: str) -> list[str]:
    return [
        "docker",
        "ps",
        "-a",
        "--format",
        "{{json .}}",
        "--filter",
        f"label=com.docker.compose.project={project}",
    ]


def argv_docker_logs(name: ContainerName, lines: int) -> list[str]:
    return ["docker", "logs", "--tail", str(clamp_lines(lines)), name]


def argv_docker_restart(name: ContainerName) -> list[str]:
    return ["docker", "restart", name]


def argv_journal_tail(lines: int) -> list[str]:
    return ["journalctl", "-u", AGENT_UNIT, "-n", str(clamp_lines(lines)), "--no-pager"]


def argv_vcgencmd_get_throttled() -> list[str]:
    return ["vcgencmd", "get_throttled"]


def argv_tailscale_status() -> list[str]:
    return ["tailscale", "status", "--json"]


def argv_smartctl_scan() -> list[str]:
    return ["smartctl", "--scan", "--json"]


def argv_smartctl_info(device: SmartDevice) -> list[str]:
    argv = ["smartctl", "--json", "-a"]
    if device.dtype is not None:
        argv += ["-d", device.dtype]
    return [*argv, device.device]


def argv_snapraid_sync() -> list[str]:
    return ["snapraid", "sync"]


def argv_power(action: PowerAction) -> list[str]:
    return ["systemctl", PowerAction(action).value]


# --- execution ---------------------------------------------------------------------------------


def _resolve(tool: str) -> str | None:
    """Absolute path of a tool on SAFE_PATH, resolved at call time."""
    return shutil.which(tool, path=SAFE_PATH)


def _query_env() -> dict[str, str]:
    """Minimal environment for short commands."""
    return {"PATH": SAFE_PATH, "LC_ALL": "C", "HOME": os.environ.get("HOME", "/root")}


def _job_env() -> dict[str, str]:
    """Jobs inherit the service environment (backup.sh needs RESTIC_* etc.), with PATH pinned."""
    return {**os.environ, "PATH": SAFE_PATH}


def _run(argv: list[str], timeout: float, *, merge_stderr: bool = False) -> Result:
    exe = _resolve(argv[0])
    if exe is None:
        return Result(RC_NOT_FOUND, "", f"{argv[0]} is not installed")
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv list from argv_* above; shell is never used
            [exe, *argv[1:]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=_query_env(),
            cwd="/",
            close_fds=True,
        )
    except subprocess.TimeoutExpired:
        return Result(RC_TIMEOUT, "", f"{argv[0]} timed out after {timeout:g}s")
    except OSError as exc:
        return Result(RC_OS_ERROR, "", f"{argv[0]} could not be started: {exc.strerror}")
    stdout = (proc.stdout or b"").decode("utf-8", "replace")[-MAX_OUTPUT_CHARS:]
    stderr = (proc.stderr or b"").decode("utf-8", "replace")[-MAX_OUTPUT_CHARS:]
    return Result(proc.returncode, stdout, stderr)


class ProcessJob:
    """A background job in its own session, so the whole process group can be stopped."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._proc = proc

    def wait(self, timeout: float | None) -> int | None:
        try:
            return self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def terminate(self) -> None:
        try:
            os.killpg(self._proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        try:
            self._proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self._proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                return
            self._proc.wait()


class SystemRunner:
    """The real `Runner`. Every method builds its own argv; none accepts a command or a path."""

    def __init__(self, config: Config) -> None:
        self._config = config

    def _checked(self, name: str) -> ContainerName:
        # Defence in depth: even a buggy caller cannot get a non-allowlisted name into an argv.
        checked = self._config.resolve_container(name)
        if checked is None:
            raise NotAllowlistedError("container is not on the allowlist")
        return checked

    def docker_ps(self) -> Result:
        return _run(argv_docker_ps(self._config.compose_project), T_DOCKER)

    def docker_logs(self, name: ContainerName, lines: int) -> Result:
        return _run(argv_docker_logs(self._checked(name), lines), T_DOCKER, merge_stderr=True)

    def docker_restart(self, name: ContainerName) -> Result:
        return _run(argv_docker_restart(self._checked(name)), T_RESTART)

    def journal_tail(self, lines: int) -> Result:
        return _run(argv_journal_tail(lines), T_DOCKER)

    def vcgencmd_get_throttled(self) -> Result:
        return _run(argv_vcgencmd_get_throttled(), T_QUICK)

    def tailscale_status(self) -> Result:
        return _run(argv_tailscale_status(), T_QUICK)

    def smartctl_scan(self) -> Result:
        return _run(argv_smartctl_scan(), T_SMART)

    def smartctl_info(self, device: SmartDevice) -> Result:
        if not is_valid_smart_device(device):
            raise NotAllowlistedError("invalid smartctl device")
        return _run(argv_smartctl_info(device), T_SMART)

    def power(self, action: PowerAction) -> Result:
        return _run(argv_power(action), T_POWER)

    def start_job(self, kind: JobKind) -> JobHandle:
        """Start a long-running job in the background, output appended to its log file."""
        kind = JobKind(kind)
        if kind is JobKind.RUN_BACKUP:
            script = self._config.backup_script
            argv = [str(script)]
            log_path = self._config.backup_log
            try:
                mode = script.stat().st_mode
            except OSError:
                raise JobStartError("backup script not found") from None
            if mode & 0o002:
                raise JobStartError("backup script is world-writable; refusing to run it as root")
        else:
            exe = _resolve("snapraid")
            if exe is None:
                raise JobStartError("snapraid is not installed")
            argv = [exe, *argv_snapraid_sync()[1:]]
            log_path = self._config.snapraid_log
        try:
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
            log_fd = os.open(log_path, flags, 0o640)
        except OSError as exc:
            raise JobStartError(f"cannot open log file: {exc.strerror}") from None
        try:
            stamp = datetime.now(UTC).isoformat(timespec="seconds")
            os.write(log_fd, f"== {stamp} pi-agent: starting {kind.value}\n".encode())
            proc = subprocess.Popen(  # noqa: S603 - fixed argv (config path or resolved binary); no shell
                argv,
                stdin=subprocess.DEVNULL,
                stdout=log_fd,
                stderr=subprocess.STDOUT,
                env=_job_env(),
                cwd="/",
                close_fds=True,
                start_new_session=True,
            )
        except OSError as exc:
            raise JobStartError(f"{kind.value} could not be started: {exc.strerror}") from None
        finally:
            os.close(log_fd)
        return ProcessJob(proc)
