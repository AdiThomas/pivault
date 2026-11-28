#!/usr/bin/env bash
# Runs every check in the repo that can run here, and says which ones it skipped.
#
# Usage:  scripts/check.sh [TARGET ...]
#   TARGET: backend agent mobile web shell workflows ansible compose   (default: all)
#
# A check whose tool is not installed (ruff, npx, shellcheck, actionlint, ansible-lint,
# ansible-playbook, docker) or whose directory does not exist is reported as SKIP, not as a
# failure. Exit code: 0 = nothing failed, 1 = at least one check failed, 2 = unknown target.
# Tools:  pip install ansible ansible-lint shellcheck-py actionlint-py
set -uo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT" || exit 1

passed=() failed=() skipped=()

# run NAME COMMAND... : run a check from the repo root and record the result.
run() {
  local name=$1
  shift
  printf '\n== %s\n' "$name"
  if (cd "$ROOT" && "$@"); then
    passed+=("$name")
  else
    failed+=("$name")
  fi
}
skip() { printf '\n== %s: SKIP (%s)\n' "$1" "$2"; skipped+=("$1"); }
have() { command -v "$1" >/dev/null 2>&1; }

check_backend() {
  if ! have ruff; then skip backend "ruff not installed (pip install -e 'backend[dev]')"; return; fi
  run backend-lint bash -c 'cd backend && ruff check . && ruff format --check .'
  run backend-tests bash -c 'cd backend && python3 -m pytest -q'
}

check_agent() {
  [ -d pi-agent ] || { skip agent "no pi-agent/"; return; }
  if ! have ruff; then skip agent "ruff not installed"; return; fi
  run agent-lint bash -c 'cd pi-agent && ruff check .'
  run agent-tests bash -c 'cd pi-agent && python3 -m pytest -q'
}

check_mobile() {
  if ! have npx; then skip mobile "node/npx not installed"; return; fi
  if [ ! -d mobile/node_modules ]; then skip mobile "run 'npm ci' in mobile/ first"; return; fi
  run mobile-tsc bash -c 'cd mobile && npx tsc --noEmit'
}

check_web() {
  [ -d web ] || { skip web "no web/ yet"; return; }
  if ! have npx || [ ! -d web/node_modules ]; then skip web "run 'npm ci' in web/ first"; return; fi
  run web bash -c 'cd web && npx tsc --noEmit && npx vitest run'
}

check_shell() {
  if ! have shellcheck; then skip shellcheck "shellcheck not installed"; return; fi
  run shellcheck bash -c 'shellcheck -x scripts/*.sh'
  # shellcheck disable=SC2016 # expanded by the inner bash
  run bash-syntax bash -c 'for f in scripts/*.sh; do bash -n "$f" || exit 1; done'
}

check_workflows() {
  if ! have actionlint; then skip actionlint "actionlint not installed"; return; fi
  run actionlint actionlint
}

check_ansible() {
  if have ansible-lint; then
    run ansible-lint bash -c 'cd infra/ansible && ansible-lint'
  else
    skip ansible-lint "ansible-lint not installed"
  fi
  if have ansible-playbook; then
    local mode
    for mode in sdcard pool; do
      run "ansible-syntax-$mode" bash -c "cd infra/ansible && ansible-playbook -i inventory.example.ini site.yml --syntax-check -e pivault_storage_mode=$mode"
    done
  else
    skip ansible-syntax "ansible-playbook not installed"
  fi
}

# compose_secrets DOCKER_COMPOSE_ARGS... : secrets go only where they are used. Caddy faces the
# network and gets PIVAULT_HOST only; the worker gets no JWT/admin secrets; postgres and redis
# get no app settings; no service copies the whole .env in with env_file.
compose_secrets() {
  local cfg
  cfg=$("$@" -f deploy/docker-compose.yml --profile monitoring config --format json) || return 1
  jq -e '
    (.services.caddy.environment | keys) == ["PIVAULT_HOST"]
    and ([.services.worker.environment | keys[] | select(test("JWT|ADMIN"))] == [])
    and ([.services.postgres, .services.redis | (.environment // {}) | keys[]
          | select(startswith("PIVAULT_"))] == [])
    and ([.services[] | select(has("env_file"))] == [])
  ' <<<"$cfg" >/dev/null || { echo "a service gets environment it should not" >&2; return 1; }
}

check_compose() {
  if ! have docker || ! docker compose version >/dev/null 2>&1; then
    skip compose "docker compose not installed"
    return
  fi
  local env_file
  env_file=$(mktemp)
  cat >"$env_file" <<'EOF'
PIVAULT_HOST=pivault.example.ts.net
POSTGRES_PASSWORD=checkcheckcheckcheck1234
PIVAULT_JWT_SECRET=check-check-check-check-check-check-1234
PIVAULT_ADMIN_EMAIL=check@example.com
PIVAULT_ADMIN_PASSWORD='check$password'
PIVAULT_STORAGE_MODE=sdcard
STORAGE_PATH=/srv/pivault/storage
POSTGRES_PATH=/srv/pivault/postgres
MONITORING_PATH=/srv/pivault/monitoring
GRAFANA_PASSWORD=checkcheck
EOF
  local -a dc=(docker compose --project-directory deploy --env-file "$env_file")
  run compose-base "${dc[@]}" -f deploy/docker-compose.yml config -q
  run compose-dev "${dc[@]}" -f deploy/docker-compose.yml -f deploy/docker-compose.dev.yml config -q
  run compose-monitoring "${dc[@]}" -f deploy/docker-compose.yml --profile monitoring config -q
  if have jq; then
    run compose-secrets compose_secrets "${dc[@]}"
  else
    skip compose-secrets "jq not installed"
  fi
  rm -f "$env_file"
}

targets=("$@")
[ ${#targets[@]} -gt 0 ] || targets=(backend agent mobile web shell workflows ansible compose)
for t in "${targets[@]}"; do
  case "$t" in
    backend) check_backend ;;
    agent) check_agent ;;
    mobile) check_mobile ;;
    web) check_web ;;
    shell) check_shell ;;
    workflows) check_workflows ;;
    ansible) check_ansible ;;
    compose | deploy) check_compose ;;
    *) echo "unknown target: $t" >&2; exit 2 ;;
  esac
done

printf '\n== summary: %d passed, %d failed, %d skipped\n' "${#passed[@]}" "${#failed[@]}" "${#skipped[@]}"
[ ${#skipped[@]} -eq 0 ] || printf '   skipped: %s\n' "${skipped[*]}"
if [ ${#failed[@]} -gt 0 ]; then
  printf '   FAILED: %s\n' "${failed[*]}"
  exit 1
fi
echo "ALL CHECKS PASSED"
