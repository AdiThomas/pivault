# pi-agent

The host-side control service of PiVault. It runs on the Raspberry Pi as root under systemd,
listens **only** on a Unix socket, and can do nothing except the fixed list of actions below.
The API container talks to it; the API adds authentication, rate limits, the audit log and
the fresh-confirmation step for reboot/shutdown. The agent itself has no authentication: whoever
can open the socket can use it, so the socket's permissions are the access control.

## Endpoints

Base URL over the socket: `http://agent` (any host name; e.g.
`curl --unix-socket /run/pivault-agent/agent.sock http://agent/status`).
There is nothing else: no `/docs`, no `/openapi.json`; every other path is a 404.

| Method & path | Request | Success response (200) |
|---|---|---|
| `GET /status` | – | see below |
| `GET /containers` | – | `[{"name": str, "state": str, "status": str, "image": str}]`, sorted by name; `[]` if Docker is unreachable |
| `GET /logs/{name}?lines=N` | `name` ∈ `backup`, `snapraid`, `agent`, or an allowlisted container name; `N` int, default 100, clamped to 1..500 | `{"name": str, "lines": [str]}` (each line ≤ 2000 chars; missing log file → `[]`) |
| `POST /actions/{action}` | JSON body optional: `{"target": str}` (≤ 64 chars, no other keys), body ≤ 4096 bytes | `{"accepted": true, "detail": str}` |

`GET /status`:

```json
{
  "cpu_percent": 7.5,
  "load_avg": [0.42, 0.36, 0.31],
  "mem_total_bytes": 8589934592,
  "mem_used_bytes": 3221225472,
  "temp_c": 48.3,
  "uptime_s": 345600,
  "throttled": {"under_voltage": false, "throttled": false, "raw": "0x0"},
  "disks": [{"mount": "/mnt/disk1", "device": "/dev/sda1", "fstype": "ext4",
             "total_bytes": 2000398934016, "used_bytes": 687194767360}],
  "smart": [{"device": "/dev/sda", "model": "Samsung SSD 870", "health": "PASSED",
             "temp_c": 34, "power_on_hours": 1210, "percent_used": 1}],
  "snapraid": {"last_sync_at": "2026-01-01T03:10:00+00:00", "last_status": "ok"},
  "backup": {"last_run_at": "2026-01-01T02:30:00+00:00", "last_status": "ok"},
  "tailscale": {"online": true, "hostname": "pivault", "ip": "100.64.0.10"},
  "job": {"running": null, "started_at": null}
}
```

Nullable: `temp_c`, `throttled` (whole object), `snapraid.*`, `backup.*`, `tailscale.hostname`,
`tailscale.ip`, `smart[].model|temp_c|power_on_hours|percent_used`. `smart[].health` is
`"PASSED" | "FAILED" | "unknown"`; `last_status` is `"ok" | "failed" | "running" | null`;
`job.running` is `"run_backup" | "snapraid_sync" | null`, `job.started_at` ISO 8601 or null.
`disks` lists only configured mount points that are mounted. SMART is cached for 5 minutes.

### Actions

| `action` | `target` | Success `detail` |
|---|---|---|
| `restart_container` | required, exact allowlisted name | `"restarted pivault-api-1"` (synchronous `docker restart`) |
| `run_backup` | must be absent/null | `"run_backup started"` (background: `/opt/pivault/scripts/backup.sh`) |
| `snapraid_sync` | must be absent/null | `"snapraid_sync started"` (background: `snapraid sync`) |
| `reboot` | must be absent/null | `"reboot in 3 seconds"` (`systemctl reboot` after the response) |
| `shutdown` | must be absent/null | `"shutdown in 3 seconds"` (`systemctl poweroff`) |

### Errors

All `/actions/*` errors are `{"accepted": false, "detail": str}`; other endpoints return
`{"detail": str}`. Request input is never echoed back.

| Status | When |
|---|---|
| 400 | malformed `Content-Length` |
| 404 | unknown action; unknown log name (`{"detail": "unknown log name"}`); unknown path |
| 409 | a job is already running, or a reboot/shutdown is pending (jobs, reboot and shutdown all refuse while one of them is in progress) |
| 413 | body over 4096 bytes |
| 422 | invalid body/`lines` (`"invalid request"`), target missing, target not allowlisted, target given to an action that takes none |
| 502 | `docker restart` failed (last line of Docker's error) |
| 503 | the job could not be started (script/binary missing, log not writable, world-writable script) |

Default container allowlist (compose naming): `pivault-api-1`, `pivault-worker-1`,
`pivault-postgres-1`, `pivault-redis-1`, `pivault-caddy-1`.

## Configuration

Defaults < `/etc/pivault/agent.toml` (optional) < environment. Never from requests.

| Environment | TOML | Default |
|---|---|---|
| `PIVAULT_AGENT_SOCKET` | `socket` | `/run/pivault-agent/agent.sock` |
| `PIVAULT_AGENT_SOCKET_GID` | `socket_gid` | unset → socket is `root:root` (the container cannot connect; a warning is logged). The unit sets 1500. |
| `PIVAULT_AGENT_FAKE` | – | off |
| `PIVAULT_AGENT_CONTAINERS` (comma list) | `containers` | the five names above |
| `PIVAULT_AGENT_MOUNTS` (comma list) | `mounts` | `/`, `/mnt/disk1`, `/mnt/disk2`, `/mnt/parity1`, `/mnt/storage` |
| `PIVAULT_AGENT_SMART_DEVICES` (`/dev/sda,/dev/sdb=sat`) | `smart_devices` | auto (`smartctl --scan`) |
| `PIVAULT_AGENT_CONFIG` | – | `/etc/pivault/agent.toml` |

TOML only: `compose_project` (`pivault`), `smart_cache_seconds` (300), `power_delay_seconds` (3),
`backup_timeout_seconds` (43200), `snapraid_timeout_seconds` (86400), and a `[paths]` table:
`backup_script`, `backup_log`, `snapraid_log`, `backup_status`, `snapraid_status`,
`thermal_zone`. Unknown keys are an error. The status files are the JSON written by
`scripts/lib.sh` (`{"last_run_at", "last_status", ...}`); the agent writes the SnapRAID one
itself after an agent-started sync.

## Install on the Pi

Raspberry Pi OS Bookworm 64-bit ships Python 3.11, which is what this targets. The Ansible
`pi_agent` role is meant to automate exactly these steps.

```sh
sudo apt install -y python3-venv smartmontools          # docker, tailscale, snapraid: other roles
sudo groupadd --system --gid 1500 pivault                # gid = PIVAULT_AGENT_GID in deploy/.env
sudo python3 -m venv /opt/pivault/pi-agent/.venv
sudo /opt/pivault/pi-agent/.venv/bin/pip install /opt/pivault/pi-agent
sudo install -m 0644 /opt/pivault/pi-agent/deploy/pivault-agent.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now pivault-agent.service
sudo curl -s --unix-socket /run/pivault-agent/agent.sock http://agent/status
```

The venv and everything the unit executes must be root-owned and not writable by any other
user (the agent runs it as root). If you use a different gid, override it with
`sudo systemctl edit pivault-agent` → `[Service]` `Environment=PIVAULT_AGENT_SOCKET_GID=…`
or in `/etc/pivault/agent.env`. Logs: `journalctl -u pivault-agent`.

The unit's sandbox is moderate on purpose: `backup.sh` and `snapraid` run as children of the
agent and inherit it, and the agent needs the Docker socket, D-Bus (for `systemctl reboot`),
raw SMART ioctls on `/dev/sd*`/`/dev/nvme*`, the Tailscale socket and the journal. The unit
file lists what is used and why the stricter options are not. Stopping or restarting the
agent also stops a backup/sync it started.

## Development (fake mode)

```sh
cd pi-agent
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest -q && ruff check . && ruff format --check .
PIVAULT_AGENT_FAKE=1 python -m pivault_agent --port 8099        # http://127.0.0.1:8099/status
PIVAULT_AGENT_FAKE=1 python -m pivault_agent --socket /tmp/agent.sock
```

Fake mode returns static, plausible data, never executes anything, and pretend jobs "run" for
5 seconds. Validation, allowlist, clamping and busy rules are the same code as in real mode.
`--port` binds `127.0.0.1` only and is refused unless `PIVAULT_AGENT_FAKE=1`.

## Threat model

**Asset:** root on the Pi. **Adversary:** anything that can reach the socket — in practice a
compromised API container (the API is the internet-facing part, through Tailscale/Caddy).

What the agent guarantees even to a hostile caller:

- **No command execution.** Only `runner.py` may spawn processes (enforced by an AST test);
  every argv is a fixed list built in code, `shell=` never appears, binaries are resolved on a
  fixed `PATH`, and every call has a timeout (5–90 s; jobs 12 h / 24 h, then killed).
- **No paths from requests.** Log names map to fixed files or to `docker logs`; no endpoint
  accepts a path, a command or free-form arguments.
- **Container names by exact set membership** against the configured allowlist (no stripping,
  case folding or normalisation), checked again inside the runner. Config rejects names with
  a leading `-`, whitespace or `/`, so even config cannot inject options.
- **Bounded input and output:** body ≤ 4096 bytes (declared or streamed), `target` ≤ 64 chars,
  unknown JSON keys rejected, `lines` clamped to 1..500, lines ≤ 2000 chars, command output
  ≤ 4 MiB, log files read from their last 1 MiB only.
- **One long job at a time;** reboot/shutdown are refused while a job runs, and a job is refused
  while a reboot/shutdown is pending. Power actions are delayed so the response gets out.
- **Socket only:** `0660 root:<PIVAULT_AGENT_SOCKET_GID>`, created under a `0177` umask and
  widened only after the group is set. No TCP outside fake mode. No `Server` header, no docs.
- **Audit:** every accepted/rejected action is logged to the journal; untrusted values are
  ASCII-escaped and cut to 80 chars.

Out of scope / accepted: the caller can still restart allowlisted containers, start backups and
reboot the Pi — that is the API's job to authorise. Denial of service through repeated
`/status` calls (SMART is cached; concurrency capped at 32). Anyone who is root, in the
`docker` group, or can write the venv, `backup.sh` or the config already owns the host.
