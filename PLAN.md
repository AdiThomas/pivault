# PiVault build plan

Status: **waiting for Ad's approval.** No Phase 1 work has started.

## 1. Phase 0 results (2026-11-16)

| Check | Result |
| --- | --- |
| `backend`: `pytest -q` | 13 passed (SQLite only) |
| `backend`: `ruff check`, `ruff format --check` | Clean |
| `mobile`: `npx tsc --noEmit` | Clean |
| `mobile`: `npm ci` | **Fails.** Lockfile is out of sync with peer dependencies (expo-font, react-dom, reanimated, gesture-handler and others are "missing from lock file"). Passes with `--legacy-peer-deps`. The `mobile-ci` workflow would fail as written. |
| `deploy`: `docker compose config` | Fails without a `.env` file (`env_file: .env` is required). Not checked beyond that. |
| Git | **The repo root is not a git repository.** Worktree isolation for subagents needs one. |

Inventory findings beyond what `PROMPT.md` already lists:

- `PIVAULT_JWT_SECRET` defaults to `change-me` and an empty value is accepted. Nothing stops the API from starting with a guessable secret.
- `.env.example` repeats the Postgres password inside `PIVAULT_DATABASE_URL`, so the two can drift.
- The login rate limiter sees Caddy's IP for every request unless forwarded headers are trusted correctly.
- Mobile and backend agree on every path, query parameter and body today.
- Caddy only proxies the API; there is no static-file block for the web app yet.

## 2. Phase 0.5: fixes before anything runs in parallel (orchestrator, ~1 hour)

1. `git init`, first commit of the current tree, `main` branch. Required for worktrees.
2. Fix the mobile lockfile so plain `npm ci` passes (add the missing peers properly, or commit an `.npmrc` with `legacy-peer-deps=true` and document why).
3. Refuse to start the API when `PIVAULT_JWT_SECRET` is unset, `change-me`, or shorter than 32 characters.
4. Build `PIVAULT_DATABASE_URL` from `POSTGRES_PASSWORD` in Compose so there is one password.
5. Add a `make check` (or `scripts/check.sh`) that runs every suite, so each subagent and the final gate use the same command.

## 3. Workstreams

Estimates are subagent working time, not calendar time. Your own time is in section 7.

### A. Backend completion (owns `backend/`) · ~1 long session

- Alembic with an initial migration matching today's tables; `create_all` removed from startup; migration runs in the container entrypoint.
- Trash: list, restore, permanent delete, and a daily ARQ cron that purges items older than 30 days (file, thumbnails and row).
- Folders: rename, move, delete (contents go to trash); folder tree guard against moving a folder into itself.
- Assets: rename, move to folder, bulk delete / move / restore.
- Search by filename, date range, kind and bounding box (lat/lon). "On this day" endpoint. Map endpoint returning lightweight points.
- Resumable uploads (tus 1.0 core + creation + termination), finishing through the same dedup and processing path as the plain upload.
- `/metrics` (Prometheus), audit log table, trusted proxy headers for the rate limiter.
- CI matrix: SQLite and a Postgres 16 service.
- **Acceptance:** `pytest` green on both databases, coverage ≥ 80% on `backend/app`, ruff clean, `alembic upgrade head` works on an empty Postgres and on a database created by today's `create_all`.

### B. pi-agent and Pi control API (owns `pi-agent/`, `backend/app/routers/pi.py`) · ~1 session

- `pi-agent`: small Python service on the host (systemd unit, Unix socket at `/run/pivault-agent.sock`, socket mounted read-write into the API container only).
- Read-only: CPU, RAM, temperature, uptime, disk usage per mount, SMART summary per drive, SnapRAID last sync and status, Tailscale status, container list and state.
- Actions (fixed allowlist, validated arguments, no shell): restart one of the named PiVault containers, run backup, run SnapRAID sync, tail the last N lines of a named log, reboot, shut down.
- API side: auth, per-user rate limit, audit log entry for every action, and a short-lived **confirmation token** (re-enter password) required for reboot and shutdown.
- A fake agent for tests and for local development on a PC.
- **Acceptance:** unit tests prove unknown actions, unknown container names, path-like arguments and oversized inputs are rejected; API tests run against the fake agent.

### C. Shared API types (owns `packages/api-types/`) · short

- Script that dumps the OpenAPI schema from the FastAPI app and generates TypeScript types with `openapi-typescript`.
- CI step that fails when the generated file is stale.
- **Acceptance:** `mobile` and `web` both import from it and typecheck.

### D. iOS app (owns `mobile/`) · the largest workstream, 2 sessions

- Photos: pinch to change grid density, month scrubber, map view, "On this day", search.
- Files: multi-select, move, rename, delete, share, folder actions.
- Transfer queue screen: every upload and download with progress, pause, resume, retry; tus for files over 50MB.
- Trash screen with restore.
- Pi tab: live stats, containers, logs, actions; Face ID plus confirm for destructive ones.
- Share extension spike ("Save to PiVault"): time-boxed. Ship it only if it works with a config plugin under EAS; otherwise write up why in the README.
- Polish: skeleton loaders, empty and error states, haptics, consistent headers.
- **Acceptance:** `tsc` clean, `expo export --platform ios` succeeds, `eas.json` valid, a list of which features need a development build instead of Expo Go.

### E. Web app for the PC (owns `web/`, static block in `deploy/Caddyfile`) · 1–2 sessions

- React + Vite + TypeScript + TanStack Query. Login, timeline with viewer, file manager with drag-and-drop upload (folders included) and download, trash, search, Pi panel, transfer list.
- PWA manifest and service worker for the app shell only (no offline data).
- Token storage: access token in memory, refresh token in an httpOnly cookie if A adds cookie support; otherwise localStorage, noted as a trade-off that is acceptable behind Tailscale.
- **Acceptance:** `tsc`, Vitest, one Playwright smoke test (login → upload → thumbnail appears), `npm run build` output served by Caddy in the dev stack.

### F. Ops and docs (owns `infra/`, `.github/`, `deploy/`, `scripts/`, `README.md`) · 1 session

- Ansible roles: base, disks (mergerfs), snapraid, docker, tailscale, pi-agent, pivault. Secrets through Ansible Vault.
- Deploy workflow: join the tailnet, SSH to the Pi, `docker compose pull && up -d`, run migrations, health check, roll back on failure.
- Prometheus and Grafana in Compose behind a profile, with a provisioned dashboard.
- `restore-test.sh`: restore a random sample from restic and compare hashes with the database.
- README: architecture diagram, PC and Pi setup, manual steps, screenshots section, roadmap.
- **Acceptance:** `ansible-lint` clean, playbook passes `--check` against a container target, all workflows pass `actionlint`.

## 4. Order and parallelism

```
0.5 fixes ─► A ─┬─► C ─┬─► D (iOS)
            B ──┘      └─► E (web)
            F (Ansible, Grafana, scripts) runs alongside A/B; final wiring after E
                                   all merged ─► independent review ─► fixes ─► final report
```

- Round 1 (parallel): A, B, and the parts of F that don't depend on new code.
- Gate: A and B publish the OpenAPI schema. I check it against section 5 before any client work starts.
- Round 2 (parallel): C first (short), then D and E together, F finishing.
- Round 3: merge, full checks, independent reviewer, fixes.

## 5. API contract additions

All under `/api`, all authenticated. Existing routes keep their shape.

| Method | Path | Request | Response |
| --- | --- | --- | --- |
| GET | /trash | `cursor`, `limit` | `AssetPage` |
| POST | /assets/{id}/restore | – | `AssetOut` |
| DELETE | /assets/{id}?permanent=true | – | 204 |
| PATCH | /assets/{id} | `{original_name?, folder_id?}` | `AssetOut` |
| POST | /assets/bulk | `{action: delete\|restore\|move, ids[], folder_id?}` | `{ok: n, failed: [{id, reason}]}` |
| GET | /search | `q`, `from`, `to`, `kind`, `bbox`, `cursor` | `AssetPage` |
| GET | /assets/on-this-day | `date?` | `AssetOut[]` grouped by year |
| GET | /assets/map | `bbox?` | `[{id, lat, lon}]` |
| PATCH | /folders/{id} | `{name?, parent_id?}` | `FolderOut` |
| DELETE | /folders/{id} | – | 204 (contents to trash) |
| POST, HEAD, PATCH, DELETE | /uploads, /uploads/{id} | tus 1.0 | tus 1.0; final PATCH returns the asset id in a header |
| GET | /pi/status | – | CPU, RAM, temp, uptime, disks, SMART, SnapRAID, Tailscale |
| GET | /pi/containers | – | `[{name, state, since}]` |
| GET | /pi/logs/{name} | `lines` (max 500) | `{lines[]}` |
| POST | /pi/confirm | `{password}` | `{confirm_token}` valid 60 s |
| POST | /pi/actions/{action} | `{target?, confirm_token?}` | `{accepted, audit_id}` |
| GET | /audit | `cursor` | audit entries |
| GET | /metrics (no `/api` prefix) | – | Prometheus text; reachable only inside the Compose network |

## 6. Risks and open questions

**Risks**

- **Nothing here can be tested on an iPhone or on the Pi by the agents.** D is verified by typecheck and bundle only. Expect a round of fixes after your first run on the phone.
- **Share extension** may not be possible without native code outside Expo. It is time-boxed and optional.
- **Background backup and Face ID** need an EAS build, which needs the paid Apple account.
- **pi-agent is the most security-sensitive part.** It runs as root on the host. The allowlist and its tests get the reviewer's first attention.
- **tus on the Pi:** partial uploads use space in `pivault/tmp`. A cleanup job removes uploads idle for 24 hours.
- **Scope.** This is several weeks of normal development. The agents can write it quickly, but integration and your device testing are the real bottleneck.

**Questions for you**

1. Pi control: is the fixed allowlist enough, or do you want a web terminal too? I recommend not adding one.
2. Web login: fine to add an httpOnly refresh cookie to the API for the web app?
3. Map view: Apple Maps through `expo-maps` on iOS and Leaflet with OpenStreetMap tiles on the web. Both are free. OK?
4. Single user for now, or should I add a second account for family? The data model supports it; the UI doesn't.
5. If D and E can't both finish cleanly, which matters more to you first: the iOS app or the PC web app?

## 7. Manual steps for Ad

- [ ] Create the GitHub repo and push (after step 2.1).
- [ ] Apple Developer Program ($99 USD/year), then `eas login` and `eas build`. Only needed for background backup, Face ID, and a home-screen app.
- [ ] Tailscale admin: enable MagicDNS and HTTPS certificates; create an OAuth client for the GitHub deploy workflow.
- [ ] GitHub secrets: Tailscale OAuth client, Pi SSH key, Ansible Vault password.
- [ ] Hardware: SSDs in enclosures on the powered hub; note each drive's UUID for the Ansible inventory.
- [ ] Run the Ansible playbook against the real Pi and report what breaks.
- [ ] Backblaze B2 bucket and restic password (optional offsite backup).
- [ ] Test on your iPhone in Expo Go and send me what's wrong.
