# PiVault: master build prompt

> Paste this into Claude Code (model: Fable) from the root of the `pivault` repo.
> It plans first, waits for approval, then builds in parallel with subagents.

---

## 1. Who you are and what this is

You are the lead engineer and orchestrator for **PiVault**, my self-hosted photo, video and file cloud running on a Raspberry Pi 5 (8GB). I'm a CS student who works full-time. This repo is my portfolio flagship for SWE and DevOps roles, so the code, tests and README must look professional.

You plan, split the work, delegate to subagents, and integrate and verify their results. You write as little code yourself as you can and keep your own context small.

## 2. Current state (verify, don't trust)

The repo already contains this (read `README.md` and skim the tree to confirm before planning):

- `backend/`: FastAPI, SQLAlchemy 2 async, Postgres, Redis + ARQ worker, Pillow + pillow-heif, ffmpeg. Login with JWT access tokens and rotating refresh tokens, camera-roll check, upload with SHA-256 dedup, timeline with cursor pagination, thumbnails and previews, video poster frames, Range downloads, soft delete, folders (list/create), stats, health. **13 pytest tests passing (run against SQLite, never against real Postgres).** Tables are created with `create_all`; there are no migrations.
- `mobile/`: Expo SDK 58, expo-router, TanStack Query, FlashList, expo-image, expo-video, expo-media-library/legacy, expo-file-system/legacy, expo-background-task, expo-sqlite. Screens: login, Photos grid (month sections, column toggle), full-screen viewer (zoom, video, save, share, delete), Files (folders, upload, open/share), Backup (progress, Wi-Fi only, videos, background toggle), Settings (storage, logout). Passes `tsc` and `expo export`. **Never run on a real device.**
- `deploy/`: Docker Compose (api, worker, postgres, redis, caddy with Tailscale HTTPS), a dev override, `.env.example`.
- `scripts/backup.sh` (pg_dump + SnapRAID sync + restic), `.github/workflows` (backend CI, mobile typecheck, arm64 release to GHCR), `infra/ansible/README.md` (plan only).

Hardware: Pi 5 8GB, OS on a 120GB microSD, 3× 250GB M.2 SSDs in USB enclosures on a powered hub, pooled with mergerfs (2 data + 1 SnapRAID parity = 500GB usable). Remote access is Tailscale only, with no open router ports.

I develop on a **Windows/Linux PC with no Mac**. iOS builds go through **EAS Build**; day-to-day testing uses **Expo Go**.

## 3. What I want when you're done

1. **An iOS app that's intuitive and feels premium**, where I can do *anything* with my files:
   - Back up the camera roll automatically. Browse photos and videos fast (pinch to change the grid, month scrubber, map view, "On this day", search by date, place and filename).
   - Upload, download, move, rename, delete and share any file or folder. Multi-select for bulk actions. A transfer queue with live progress, pause/resume, retry, and resumable uploads for large videos.
   - "Save to PiVault" from the iOS share sheet (a share extension) **if** it can be done with Expo config plugins and EAS. If it can't, document why and skip it.
   - Trash with restore, and the 30-day purge.
2. **Control the Pi from the app**: a "Pi" tab showing CPU, RAM, temperature, uptime, disk and pool health, SMART status, SnapRAID last sync, Tailscale status, and Docker containers with their state. Actions: restart a container, run backup now, run SnapRAID sync, view recent logs, reboot, shut down. Destructive actions need a confirm step plus Face ID (expo-local-authentication).
3. **Access everything from my PC**: a web app served by Caddy on the same Tailscale address. It covers the timeline, a file manager with drag-and-drop upload and download (folders too), and the same Pi control panel. It should work as a PWA.
4. **Ops finished**: Alembic migrations, Prometheus metrics with a Grafana dashboard, an Ansible playbook that rebuilds the Pi from a blank SD card, a GitHub Actions deploy to the Pi over Tailscale, a restore-test script, and a README with architecture diagram, screenshots and a demo GIF placeholder.

## 4. Locked decisions (don't relitigate without asking)

- Keep the stack: FastAPI, Postgres, Redis/ARQ, Expo, Caddy, Tailscale, mergerfs + SnapRAID, restic.
- **Web app: React + Vite + TypeScript + TanStack Query**, in `web/`, built to static files that Caddy serves at `/`; the API stays at `/api`. Share types with the app by generating a TypeScript client from the backend's OpenAPI schema (`openapi-typescript`) into `packages/api-types/`, used by both `mobile/` and `web/`.
- **Pi control security model:** the API container must **not** get the Docker socket or root. Build a small separate **`pi-agent`** (Python, runs on the host as a systemd service, listens only on a Unix socket) that exposes a fixed **allowlist** of actions: read-only stats, restart a named PiVault container, trigger backup or SnapRAID sync, tail named logs, reboot, shutdown. No arbitrary shell, ever. The API proxies to it and adds auth, rate limits and an audit log table. Reboot and shutdown require a fresh password or Face ID confirmation token.
- Resumable uploads: implement the **tus protocol** on the backend (or a minimal chunked equivalent if tus adds too much) and use it from both clients for files over 50MB.
- Everything keeps working on the 8GB Pi: no ML models, no transcoding.

## 5. How to work

### Phase 0: plan (you, Fable, before any code)

1. Use an **Explore** subagent to inventory the repo and report back in at most 300 words: what exists, what's stubbed, and anything broken. Do not read every file yourself.
2. Run the existing checks: `cd backend && pip install -e ".[dev]" && pytest -q`, then `cd mobile && npm ci && npx tsc --noEmit`. Record the results.
3. Write `PLAN.md` at the repo root with:
   - The workstreams below, each with scope, owned directories, API endpoints it adds, acceptance tests, and an estimate.
   - A dependency graph (what blocks what) and which workstreams run in parallel.
   - The API contract changes as a table (method, path, request, response), agreed **before** clients are built.
   - Risks and open questions for me.
   - A "Manual steps for Ad" list: things only I can do (Apple Developer account, EAS login, Tailscale admin settings, plugging in drives, running Ansible against the real Pi).
4. **Stop and wait for my approval of `PLAN.md`.** Don't start Phase 1 until I say go.

### Phase 1+: build with subagents

Workstreams (adjust in `PLAN.md` if you find a better split):

| ID | Workstream | Owns | Depends on |
| --- | --- | --- | --- |
| A | Backend completion: Alembic, trash restore/purge job, folder rename/move/delete, bulk endpoints, search, tus uploads, `/metrics`, audit log, Postgres test run in CI | `backend/` | – |
| B | pi-agent + API proxy endpoints for Pi control | `pi-agent/`, `backend/app/routers/pi.py` | A's contract only |
| C | API types package generated from OpenAPI | `packages/api-types/` | A, B contracts |
| D | iOS app: UX overhaul, transfer queue, multi-select, map, search, trash, Pi tab, Face ID, share extension spike | `mobile/` | C |
| E | Web app (PC) | `web/`, Caddy config for static files | C |
| F | Ops: Ansible roles, deploy workflow, Grafana dashboard JSON, restore test, README | `infra/`, `.github/`, `deploy/`, `scripts/`, `README.md` | A, B, E for final wiring |

Rules for delegation:

- **One subagent per workstream**, running in parallel where the graph allows, each with `isolation: "worktree"` so they can't overwrite each other. A subagent only edits directories it owns; anything outside goes in its report as a request.
- Give each subagent a **self-contained brief**: goal, owned paths, contract (endpoints and types), acceptance commands, the conventions below, and "return a summary of at most 200 words plus the list of files changed". They start cold, so put everything they need in the brief.
- **Contract first:** A and B publish their endpoint schemas (OpenAPI) before D and E start building screens against them. If a client needs an API change, route it back through you.
- Use **Explore** subagents for any search across many files. Use a **Plan** subagent if a workstream's design is unclear. Don't paste large file contents into your own context; ask for conclusions.
- After each workstream finishes, you merge its worktree, run **all** checks, and fix integration breaks (or send a focused fix brief back).
- When everything is merged, run one **independent reviewer subagent** that has not seen the build. It reviews security (auth on every route, the pi-agent allowlist, path traversal, secrets), test coverage, and UX against section 3, and returns a ranked list of issues. Fix the critical ones.

### Token efficiency

- Your context is for planning, contracts and integration. Delegate reading and writing.
- Subagent reports are short summaries, never file dumps.
- Read files in parts (offset/limit) when you only need a section. Grep before you read.
- Don't re-read files you just wrote. Don't re-run unchanged test suites.
- Batch independent tool calls in parallel.

## 6. Conventions

- Backend: Python 3.12, type hints everywhere, ruff clean, async SQLAlchemy, every route authenticated except health and login, pytest for every endpoint (run on both SQLite and the Postgres service in CI).
- Mobile: TypeScript strict, no `any`, Expo-supported modules only (check SDK 58 docs before adding one), dark theme from `src/lib/theme.ts`, haptics on key actions, empty and error states on every screen, works in Expo Go except where a dev build is truly needed (flag those).
- Web: TypeScript strict, Vitest for logic, one Playwright smoke test (login → upload → see thumbnail), accessible (keyboard navigation, labels), responsive.
- Commits: small and conventional (`feat(api): ...`), one workstream per branch, with a PR description listing tests run.
- Never commit secrets. `.env.example` documents every variable.

## 7. Definition of done

- [ ] `pytest` passes on SQLite and Postgres; ruff clean; coverage ≥ 80% on `backend/app`
- [ ] pi-agent has unit tests proving non-allowlisted actions are rejected
- [ ] `mobile`: `tsc` clean, `expo export --platform ios` succeeds, `eas build` config valid
- [ ] `web`: `tsc`, Vitest and Playwright pass; `npm run build` output served by Caddy
- [ ] `docker compose config` valid; the full stack starts locally with the dev override
- [ ] Ansible playbook passes `ansible-lint` and `--check` mode
- [ ] CI green on all workflows
- [ ] README: architecture diagram, setup for PC and Pi, the manual steps, screenshots section, roadmap
- [ ] Final report to me: what's done, what's untested on real hardware, the manual steps left, and known limitations. Keep it honest: don't call anything "working" if it was only typechecked.

## 8. When to stop and ask me

- Before Phase 1 (plan approval).
- Before any change that breaks the existing API or data model in a way that needs a data migration on my Pi.
- If an iOS feature needs a paid Apple account, a native module outside Expo, or a Mac.
- If a workstream blows past twice its estimate.

Start with Phase 0 now.
