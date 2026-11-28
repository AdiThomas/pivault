#!/usr/bin/env bash
# Moves PiVault's data from the microSD card (sdcard mode) to the SSD pool (pool mode).
#
# Usage:  sudo /opt/pivault/scripts/migrate-to-pool.sh [--dry-run] [--yes]
#   --dry-run   show what would be copied and change nothing (the stack keeps running)
#   --yes       do not ask for confirmation
#
# Before running: the SSDs are formatted and mounted at /mnt/disk1, /mnt/disk2, /mnt/parity1
# and the mergerfs pool is up at /mnt/storage (deploy/SETUP.md, "When the drives arrive").
#
# What it does:
#   1. checks: root, deploy/.env, the destinations are real mounts, enough free space
#   2. takes the backup lock (no nightly backup mid-copy) and runs `docker compose down`
#      (named volumes such as Caddy's certificates are kept): the downtime starts here
#   3. rsync -aHX --numeric-ids --checksum --delete:
#        <STORAGE_PATH>/pivault/  -> /mnt/storage/pivault/
#        <POSTGRES_PATH>/         -> /mnt/disk1/postgres/
#        <MONITORING_PATH>/       -> /mnt/disk1/monitoring/   (only if it exists)
#      then a second checksum pass that must find no differences
#   4. deploy/.env: PIVAULT_STORAGE_MODE=pool and the three paths (old file kept as
#      .env.before-pool-<timestamp>); Docker is told to wait for the mounts at boot
#   5. docker compose up -d and waits for postgres, api, worker and caddy to be healthy.
#      If they are not, the old .env is put back and the stack restarted on the SD-card data.
#
# Safe to re-run: rsync only copies what is missing or different, and once deploy/.env points
# at the pool the copy is skipped; the script then only starts the stack and checks health.
# The old data on the SD card is NOT deleted; the script prints the command for that.
#
# Environment: PIVAULT_DIR (/opt/pivault), DST_STORAGE (/mnt/storage), DST_POSTGRES
#   (/mnt/disk1/postgres), DST_MONITORING (/mnt/disk1/monitoring), HEALTH_TIMEOUT (300 s).
#
# Using Ansible? Afterwards set `pivault_storage_mode: pool` in group_vars/all.yml (and the
# disk UUIDs), otherwise the next playbook run renders deploy/.env back to the SD-card paths.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source-path=SCRIPTDIR source=lib.sh
. "$SCRIPT_DIR/lib.sh"

usage() { sed -n '2,32p' "$0" | sed 's/^# \{0,1\}//'; }

DRY_RUN=0
ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --yes | -y) ASSUME_YES=1 ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done

PIVAULT_DIR=${PIVAULT_DIR:-/opt/pivault}
DEPLOY_DIR="$PIVAULT_DIR/deploy"
ENV_FILE="$DEPLOY_DIR/.env"
DST_STORAGE=${DST_STORAGE:-/mnt/storage}
DST_POSTGRES=${DST_POSTGRES:-/mnt/disk1/postgres}
DST_MONITORING=${DST_MONITORING:-/mnt/disk1/monitoring}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-300}
LOCK_FILE=${PIVAULT_LOCK_FILE:-/run/lock/pivault-backup.lock}
RSYNC_OPTS=(-aHX --numeric-ids --checksum --delete)

need_root
[ -f "$ENV_FILE" ] || die "$ENV_FILE not found (run scripts/pi-bootstrap.sh or Ansible first)"
for tool in rsync docker mountpoint flock; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is not installed"
done

SRC_STORAGE=$(env_get "$ENV_FILE" STORAGE_PATH)
SRC_POSTGRES=$(env_get "$ENV_FILE" POSTGRES_PATH)
SRC_MONITORING=$(env_get "$ENV_FILE" MONITORING_PATH)
[ -n "$SRC_STORAGE" ] && [ -n "$SRC_POSTGRES" ] || die "STORAGE_PATH / POSTGRES_PATH missing in $ENV_FILE"

same_path() { [ "$(realpath -m "$1")" = "$(realpath -m "$2")" ]; }

cd "$DEPLOY_DIR"

start_and_check() {
  log "starting the stack"
  docker compose up -d --remove-orphans
  log "waiting up to ${HEALTH_TIMEOUT}s for postgres, api, worker and caddy"
  wait_healthy "$HEALTH_TIMEOUT" postgres api worker caddy
}

# ---- already migrated? -------------------------------------------------------------------------
if same_path "$SRC_STORAGE" "$DST_STORAGE" && same_path "$SRC_POSTGRES" "$DST_POSTGRES"; then
  log "deploy/.env already points at the pool ($DST_STORAGE, $DST_POSTGRES); nothing to copy"
  [ "$DRY_RUN" -eq 1 ] && exit 0
  env_set "$ENV_FILE" PIVAULT_STORAGE_MODE pool
  if start_and_check; then
    docker compose ps
    log "OK: PiVault runs from the pool"
    exit 0
  fi
  docker compose logs --tail 40 api postgres || true
  die "the stack is not healthy; see the logs above"
fi

# ---- checks ------------------------------------------------------------------------------------
for mp in "$DST_STORAGE" "$(dirname "$DST_POSTGRES")"; do
  mountpoint -q "$mp" || die "$mp is not a mount point. Mount the SSDs and the pool first (deploy/SETUP.md)."
done
[ -d "$SRC_STORAGE/pivault" ] || die "$SRC_STORAGE/pivault does not exist; nothing to migrate"
[ -d "$SRC_POSTGRES" ] || die "$SRC_POSTGRES does not exist; nothing to migrate"

need_storage=$(du -sb "$SRC_STORAGE/pivault" | cut -f1)
need_pg=$(du -sb "$SRC_POSTGRES" | cut -f1)
free_storage=$(df -B1 --output=avail "$DST_STORAGE" | tail -n 1 | tr -d ' ')
free_pg=$(df -B1 --output=avail "$(dirname "$DST_POSTGRES")" | tail -n 1 | tr -d ' ')
log "storage: $(numfmt --to=iec "$need_storage") to copy, $(numfmt --to=iec "$free_storage") free on $DST_STORAGE"
log "postgres: $(numfmt --to=iec "$need_pg") to copy, $(numfmt --to=iec "$free_pg") free on $(dirname "$DST_POSTGRES")"
# disk1 holds Postgres and is also part of the pool, so the pool must fit both. 1 GiB headroom.
headroom=1073741824
[ $((need_pg + headroom)) -lt "$free_pg" ] || die "not enough free space for Postgres on $(dirname "$DST_POSTGRES")"
[ $((need_storage + need_pg + headroom)) -lt "$free_storage" ] || die "not enough free space on $DST_STORAGE"

if [ "$DRY_RUN" -eq 1 ]; then
  log "DRY RUN: files that would be copied (nothing is changed, the stack keeps running)"
  rsync "${RSYNC_OPTS[@]}" --dry-run --itemize-changes --stats "$SRC_STORAGE/pivault/" "$DST_STORAGE/pivault/" | tail -n 25
  rsync "${RSYNC_OPTS[@]}" --dry-run --stats "$SRC_POSTGRES/" "$DST_POSTGRES/" | tail -n 16
  exit 0
fi

cat <<EOF

  This will:
    - stop PiVault (docker compose down)
    - copy $SRC_STORAGE/pivault  ->  $DST_STORAGE/pivault
    - copy $SRC_POSTGRES  ->  $DST_POSTGRES
    - switch deploy/.env to pool mode and start PiVault again
  The SD-card copy is kept. Anything already in the two destinations that is not in the
  source is DELETED (they belong to PiVault alone).

EOF
if [ "$ASSUME_YES" -ne 1 ]; then
  [ -t 0 ] || die "not a terminal: pass --yes to run without the prompt"
  read -r -p "Type 'migrate' to continue: " answer
  [ "$answer" = migrate ] || die "cancelled"
fi

# ---- stop --------------------------------------------------------------------------------------
exec 9>"$LOCK_FILE"
log "waiting for a running backup to finish (if any)"
flock -w 3600 9 || die "a backup has held the lock for an hour; try again later"

log "stopping the stack"
docker compose down

# ---- copy + verify -----------------------------------------------------------------------------
copy_tree() {
  local src=$1 dst=$2 diff
  log "copying $src -> $dst"
  mkdir -p "$dst"
  rsync "${RSYNC_OPTS[@]}" --info=progress2 "$src/" "$dst/" || return 1
  log "verifying $dst (second checksum pass)"
  diff=$(rsync "${RSYNC_OPTS[@]}" --dry-run --itemize-changes "$src/" "$dst/")
  if [ -n "$diff" ]; then
    printf '%s\n' "$diff" | head -n 20
    return 1
  fi
}

if ! copy_tree "$SRC_STORAGE/pivault" "$DST_STORAGE/pivault" || ! copy_tree "$SRC_POSTGRES" "$DST_POSTGRES"; then
  log "copy verification FAILED; restarting on the SD-card data (deploy/.env unchanged)"
  docker compose up -d || true
  die "migration aborted; fix the problem above and re-run"
fi
NEW_MONITORING=$SRC_MONITORING
if [ -n "$SRC_MONITORING" ] && [ -d "$SRC_MONITORING" ] && ! same_path "$SRC_MONITORING" "$DST_MONITORING"; then
  if copy_tree "$SRC_MONITORING" "$DST_MONITORING"; then
    NEW_MONITORING=$DST_MONITORING
  else
    log "WARNING: monitoring data not copied; Prometheus/Grafana stay on $SRC_MONITORING"
  fi
fi

# ---- switch ------------------------------------------------------------------------------------
backup_env="$ENV_FILE.before-pool-$(date +%Y%m%d-%H%M%S)"
cp -p "$ENV_FILE" "$backup_env"
env_set "$ENV_FILE" PIVAULT_STORAGE_MODE pool
env_set "$ENV_FILE" STORAGE_PATH "$DST_STORAGE"
env_set "$ENV_FILE" POSTGRES_PATH "$DST_POSTGRES"
[ -z "$NEW_MONITORING" ] || env_set "$ENV_FILE" MONITORING_PATH "$NEW_MONITORING"
log "deploy/.env switched to pool mode (previous file: $backup_env)"

# Same drop-in as the Ansible docker role: after a reboot with a missing SSD, Docker stays down
# instead of starting PiVault on empty directories on the SD card.
mkdir -p /etc/systemd/system/docker.service.d
cat >/etc/systemd/system/docker.service.d/10-pivault-mounts.conf <<EOF
# Written by scripts/migrate-to-pool.sh (same as the Ansible docker role, pool mode).
[Unit]
RequiresMountsFor=$DST_STORAGE $(dirname "$DST_POSTGRES")
EOF
systemctl daemon-reload

if ! start_and_check; then
  docker compose logs --tail 40 api postgres || true
  log "NOT healthy on the pool: rolling back to the SD-card data"
  docker compose down || true
  cp -p "$backup_env" "$ENV_FILE"
  rm -f /etc/systemd/system/docker.service.d/10-pivault-mounts.conf
  systemctl daemon-reload
  docker compose up -d || true
  die "rolled back; PiVault runs from the SD card again. Re-run after fixing the problem."
fi

docker compose ps
cat <<EOF

  OK: PiVault now runs from the SSD pool.
  - Check the app (timeline, open a few photos), then free the SD card with:
      sudo rm -rf $SRC_STORAGE $SRC_POSTGRES
  - Using Ansible? Set pivault_storage_mode: pool (and the disk UUIDs) in
    infra/ansible/group_vars/all.yml before the next playbook run.
  - SnapRAID: run 'sudo snapraid sync' once now (the nightly backup does it from now on).
  - The next restic backup sees new paths; restic deduplicates, so little is uploaded again.

EOF
