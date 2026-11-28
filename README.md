# PiVault

Self-hosted photo, video and file cloud on a Raspberry Pi 5, with a custom iPhone app.
Back up your camera roll, browse a fast timeline, and upload or download any file from anywhere over Tailscale.

```
iPhone app (Expo) ──Tailscale──► Caddy ──► FastAPI ──► Postgres
                                              │  └──► Redis ──► Worker (thumbnails, EXIF, video posters)
                                              └──► /mnt/storage (mergerfs + SnapRAID) ──► restic offsite
```

| Part | Stack |
| --- | --- |
| `backend/` | Python 3.12, FastAPI, SQLAlchemy 2 (async), ARQ worker, Pillow + pillow-heif, ffmpeg |
| `mobile/` | React Native, Expo SDK 58, expo-router, TanStack Query, FlashList, expo-image, expo-video |
| `pi-agent/` | Python, FastAPI over a Unix socket, systemd |
| `deploy/` | Docker Compose, Caddy (HTTPS via Tailscale), Postgres 16, Redis 7, optional Prometheus + Grafana |
| `infra/` | Ansible (Raspberry Pi OS Lite 64-bit, Trixie or Bookworm) |
| `scripts/` | Bootstrap, SD-card-to-SSD migration, nightly `pg_dump` + SnapRAID sync + restic backup, restore drill |
| `.github/` | CI (backend, agent, mobile, ops), arm64 image release to GHCR + Tailscale SSH deploy |

**Setting up the Pi? Start with [deploy/SETUP.md](deploy/SETUP.md)**: flash the SD card, run one
script (or Ansible from Windows via WSL), open the iPhone app in Expo Go, and later move the data to
the SSDs.

## Layout

| Path | What |
| --- | --- |
| `backend/` | API + worker image |
| `pi-agent/` | Host service behind the Pi tab (Unix socket `/run/pivault-agent/agent.sock`, group `pivault` gid 1500) |
| `mobile/` | iPhone app (Expo) |
| `deploy/` | `docker-compose.yml` (+ `docker-compose.dev.yml` for the PC), `Caddyfile`, `.env.example`, Prometheus/Grafana, [SETUP.md](deploy/SETUP.md) |
| `infra/ansible/` | Rebuilds the Pi from a fresh SD card ([README](infra/ansible/README.md)) |
| `scripts/` | `pi-bootstrap.sh` (no-Ansible setup), `migrate-to-pool.sh`, `backup.sh`, `restore-test.sh`, `snapraid-scrub.sh`, `deploy.sh`, `check.sh` |

## Storage modes

| Mode | Data | Database | Parity |
| --- | --- | --- | --- |
| `sdcard` (until the SSDs arrive) | `/srv/pivault/storage` | `/srv/pivault/postgres` | none |
| `pool` (final) | `/mnt/storage` = mergerfs of `/mnt/disk1` + `/mnt/disk2` (1 TB) | `/mnt/disk1/postgres` | SnapRAID on `/mnt/parity1` |

`PIVAULT_STORAGE_MODE`, `STORAGE_PATH` and `POSTGRES_PATH` in `deploy/.env` select it (Ansible:
`pivault_storage_mode`). `scripts/migrate-to-pool.sh` moves a running install from one to the other.

Uploads (tus and multipart) are refused with HTTP 507 when they would leave less than
`PIVAULT_MIN_FREE_BYTES` (default 10 GiB) free on the storage disk; `/api/stats` reports
`min_free_bytes` and `low_space`. In `sdcard` mode that disk also holds the OS and Postgres.
Until restic is configured, photos exist only on the SD card: keep iCloud Photos on.

## Checks

```bash
scripts/check.sh            # everything that can run here; missing tools are reported as SKIP
scripts/check.sh backend    # or: agent mobile web shell workflows ansible compose
```

CI runs the same: `backend-ci` (SQLite + Postgres, coverage), `agent-ci`, `mobile-ci`, `ops-ci`
(shellcheck, actionlint, ansible-lint, playbook syntax check in both storage modes, compose config).

## Local development (on your PC)

```bash
cd deploy
cp .env.example .env            # fill in passwords + JWT secret (openssl rand -hex 32)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build   # api, worker, postgres, redis
# API docs: http://localhost:8000/docs  (Pi tab: fake data)
```

```bash
cd mobile
npm ci
npx expo start                  # or --tunnel; scan the QR code with the iPhone Camera (Expo Go)
```

In the app, use `http://<your-PC-LAN-IP>:8000` as the server for the PC backend, or
`https://pivault.<tailnet>.ts.net` for the Pi.

## Releases

Pushing a tag `v*` builds the arm64 image to `ghcr.io/<owner>/pivault-api:<tag>`. If these
repository secrets exist, it then deploys to the Pi over Tailscale SSH with `scripts/deploy.sh`
(rolls back if the api is not healthy); without them the deploy job is skipped:

| Secret | Value |
| --- | --- |
| `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET` | Tailscale OAuth client (scope: auth keys, tag `tag:ci`) |
| `PIVAULT_SSH_HOST` | `pivault` (MagicDNS name) |
| `PIVAULT_SSH_USER` | your Pi user |

On the Pi: `sudo tailscale set --ssh`, and allow `tag:ci` to SSH to it in the tailnet policy.
The image package on GHCR is private by default: make it public, or `docker login ghcr.io` on
the Pi with a token that has `read:packages`. A private repo also needs read access from the Pi
for `git fetch` (see SETUP.md).

## Installing the app on your iPhone without a Mac

- **Free:** Expo Go, for development. Background backup may not behave like a real build.
- **Real app:** join the Apple Developer Program ($99 USD/year), then `npx eas-cli@latest build --platform ios --profile preview`.
  Expo builds and signs in the cloud; install from the link it gives you.

## Status

Backend MVP, app skeleton, pi-agent, Ansible and ops scripts are in place. The Pi runs in
SD-card mode until the SSDs arrive. Next: web app (`web/`), then pool mode on the SSDs.
