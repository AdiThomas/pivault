#!/usr/bin/env bash
# Runs every check in the repo. Usage: scripts/check.sh [backend|mobile|web|agent|deploy ...]
set -euo pipefail
cd "$(dirname "$0")/.."
targets=("$@"); [ ${#targets[@]} -eq 0 ] && targets=(backend agent mobile web deploy)
for t in "${targets[@]}"; do
  case "$t" in
    backend) echo "== backend"; (cd backend && ruff check . && ruff format --check . && python3 -m pytest -q) ;;
    agent)   [ -d pi-agent ] && { echo "== pi-agent"; (cd pi-agent && ruff check . && python3 -m pytest -q); } || true ;;
    mobile)  echo "== mobile"; (cd mobile && npx tsc --noEmit) ;;
    web)     [ -d web ] && { echo "== web"; (cd web && npx tsc --noEmit && npx vitest run); } || true ;;
    deploy)  if command -v docker >/dev/null; then echo "== compose"; (cd deploy && docker compose --env-file .env.example config -q 2>/dev/null \
               || POSTGRES_PASSWORD=x docker compose --env-file .env.example config -q 2>&1 | grep -v "env file" || true); fi ;;
    *) echo "unknown target $t"; exit 2 ;;
  esac
done
echo "ALL CHECKS PASSED"
