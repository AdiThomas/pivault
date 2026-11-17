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
| `deploy/` | Docker Compose, Caddy (HTTPS via Tailscale), Postgres 16, Redis 7 |
| `scripts/` | Nightly `pg_dump` + SnapRAID sync + restic backup |
| `.github/` | CI (ruff + pytest, TypeScript), arm64 image release to GHCR |

## Run the backend tests

```bash
cd backend
pip install -e ".[dev]"
pytest -q          # 13 tests: auth, upload + dedup, thumbnails, video posters, Range, pagination, folders
```

## Local development (on your PC)

```bash
cd deploy
cp .env.example .env            # fill in passwords + JWT secret (openssl rand -hex 32)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build api worker postgres redis
# API docs: http://localhost:8000/docs
```

```bash
cd mobile
npm install
npx expo start                  # scan the QR code with Expo Go on your iPhone
```

In the app, use `http://<your-PC-LAN-IP>:8000` as the server and the admin email/password from `.env`.

## Deploy on the Pi

1. Pi OS Lite (64-bit) on the SD card. Mount the SSDs, set up mergerfs at `/mnt/storage` and SnapRAID.
2. Install Docker and Tailscale; run `sudo tailscale up` and enable HTTPS certificates in the Tailscale admin console.
3. Copy this repo to `/opt/pivault`, then:
   ```bash
   cd /opt/pivault/deploy
   cp .env.example .env         # PIVAULT_HOST = your Pi's *.ts.net name
   docker compose up -d --build
   ```
4. Install Tailscale on your iPhone, open PiVault, enter `https://<pi-name>.<tailnet>.ts.net`.
5. Add `scripts/backup.sh` to root's crontab (see the comment at the top of the script).

## Installing the app on your iPhone without a Mac

- **Free:** Expo Go, for development. Background backup may not behave like a real build.
- **Real app:** join the Apple Developer Program ($99 USD/year), then `npx eas-cli@latest build --platform ios --profile preview`.
  Expo builds and signs in the cloud; install from the link it gives you.

## Status

Phase 1 (backend MVP) and the phase 2 app skeleton are done. Next: Alembic migrations, trash purge job,
Prometheus metrics, Ansible playbook. See the architecture doc for the full roadmap.
