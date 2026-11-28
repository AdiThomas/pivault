#!/usr/bin/env bash
# Deploys one release on the Pi and rolls back if the API does not come up healthy.
# The release workflow pipes this file to the Pi over SSH; it also works by hand:
#
# Usage:  /opt/pivault/scripts/deploy.sh TAG IMAGE
#   e.g.  deploy.sh v1.2.0 ghcr.io/you/pivault-api:v1.2.0
#   Run as the login user (member of the docker group), not root. When the checkout is
#   root-owned (pi-bootstrap.sh does that), git and deploy/.env changes go through `sudo -n`,
#   so the user needs passwordless sudo.
#
# What it does:
#   1. git fetch --tags && git checkout TAG in $PIVAULT_DIR (default /opt/pivault)
#   2. records the image the api container runs now
#   3. PIVAULT_IMAGE=IMAGE docker compose pull api worker && docker compose up -d
#   4. waits up to HEALTH_TIMEOUT seconds (default 120) for the api healthcheck
#   5. healthy: writes PIVAULT_IMAGE=IMAGE to deploy/.env and refreshes the pi-agent if its
#      source changed (needs passwordless sudo; skipped with a note otherwise)
#      unhealthy: starts the recorded image again, checks the old commit out, exits 1.
#      Migrations that already ran are NOT undone; keep them backwards compatible.
set -euo pipefail

if [ $# -ne 2 ]; then
  sed -n '2,19p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//' >&2 || echo "usage: deploy.sh TAG IMAGE" >&2
  exit 2
fi
TAG=$1
NEW_IMAGE=$2
PIVAULT_DIR=${PIVAULT_DIR:-/opt/pivault}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-120}

say() { printf '%s %s\n' "$(date -Is)" "$*"; }

# Root-owned checkout: write through sudo. safe.directory: git refuses repos owned by others.
SUDO=()
setup_sudo() {
  if [ ! -w "$PIVAULT_DIR/.git" ] || [ ! -w "$PIVAULT_DIR/deploy/.env" ]; then
    if ! sudo -n true 2>/dev/null </dev/null; then
      say "$PIVAULT_DIR is not writable by $(id -un) and sudo needs a password; cannot deploy"
      exit 1
    fi
    SUDO=(sudo -n)
  fi
}
repo_git() { "${SUDO[@]}" git -c "safe.directory=$PIVAULT_DIR" -C "$PIVAULT_DIR" "$@"; }

api_health() {
  local cid
  cid=$(docker compose ps -q api 2>/dev/null | head -n 1)
  [ -n "$cid" ] || { echo "missing"; return; }
  docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || echo "missing"
}

wait_healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT)) status=""
  while [ "$SECONDS" -lt "$deadline" ]; do
    status=$(api_health)
    [ "$status" = "healthy" ] && return 0
    sleep 5
  done
  say "api is '$status' after ${HEALTH_TIMEOUT}s"
  return 1
}

# Replace or append PIVAULT_IMAGE in deploy/.env so later `docker compose up` runs agree.
persist_image() {
  local image=$1 env_file="$PIVAULT_DIR/deploy/.env"
  if grep -q '^PIVAULT_IMAGE=' "$env_file"; then
    "${SUDO[@]}" sed -i "s|^PIVAULT_IMAGE=.*|PIVAULT_IMAGE=$image|" "$env_file"
  else
    printf 'PIVAULT_IMAGE=%s\n' "$image" | "${SUDO[@]}" tee -a "$env_file" >/dev/null
  fi
}

# Reinstall the host agent when pi-agent/ differs from what its venv was built from.
# The stamp file is shared with the Ansible `pi_agent` role.
refresh_agent() {
  local venv="$PIVAULT_DIR/pi-agent/.venv" want have=""
  want=$(repo_git rev-parse "HEAD:pi-agent" 2>/dev/null) || return 0
  [ -d "$venv" ] || { say "pi-agent venv not found (run the Ansible pi_agent role); skipping"; return 0; }
  [ -r "$venv/.installed-rev" ] && have=$(cat "$venv/.installed-rev")
  [ "$want" != "$have" ] || return 0
  if ! sudo -n true 2>/dev/null; then
    say "pi-agent changed but sudo needs a password: run 'ansible-playbook site.yml --tags pi_agent'"
    return 0
  fi
  say "pi-agent changed; reinstalling"
  sudo -n "$venv/bin/pip" install --quiet --upgrade "$PIVAULT_DIR/pi-agent"
  printf '%s\n' "$want" | sudo -n tee "$venv/.installed-rev" >/dev/null
  sudo -n systemctl restart pivault-agent.service
}

# Everything below runs inside main() so bash has read the whole script before any command
# can touch stdin (the workflow pipes this file through `ssh ... bash -s`).
main() {
  setup_sudo
  cd "$PIVAULT_DIR"
  previous_ref=$(repo_git rev-parse HEAD)
  say "fetching $TAG"
  repo_git fetch --tags --force --prune origin
  repo_git checkout --quiet --detach "$TAG"

  cd "$PIVAULT_DIR/deploy"
  previous_image=""
  if cid=$(docker compose ps -q api 2>/dev/null | head -n 1) && [ -n "$cid" ]; then
    previous_image=$(docker inspect --format '{{.Config.Image}}' "$cid")
  fi
  say "current image: ${previous_image:-none}"

  rollback() {
    say "ROLLING BACK"
    repo_git checkout --quiet --detach "$previous_ref" || true
    if [ -z "$previous_image" ]; then
      say "no previous image was running; nothing to roll back to"
      return
    fi
    PIVAULT_IMAGE=$previous_image docker compose up -d || true
    if wait_healthy; then
      say "rolled back to $previous_image"
    else
      say "the previous image is not healthy either; the Pi needs attention"
    fi
  }

  say "deploying $NEW_IMAGE"
  if ! PIVAULT_IMAGE=$NEW_IMAGE docker compose pull api worker ||
    ! PIVAULT_IMAGE=$NEW_IMAGE docker compose up -d --remove-orphans ||
    ! wait_healthy; then
    docker compose logs --tail 40 api || true
    rollback
    exit 1
  fi

  persist_image "$NEW_IMAGE"
  refresh_agent || say "pi-agent refresh failed; run 'ansible-playbook site.yml --tags pi_agent'"
  docker image prune -f >/dev/null || true
  say "deployed $TAG ($NEW_IMAGE), api healthy"
}

main
