#!/usr/bin/env bash
# Weekly SnapRAID scrub: re-reads part of the array and checks it against parity to catch
# silent corruption (bit rot) while it can still be repaired.
#
# Usage:  sudo /opt/pivault/scripts/snapraid-scrub.sh
#   Runs from pivault-snapraid-scrub.timer (installed by the Ansible `snapraid` role).
#   Shares the lock with backup.sh, so a scrub waits (up to 2 h) for a running backup.
#
# Does nothing (exit 0) in sdcard mode: PIVAULT_STORAGE_MODE from the environment or
# /opt/pivault/deploy/.env (COMPOSE_DIR).
#
# Environment (or /etc/pivault/backup.env):
#   SNAPRAID_SCRUB_PERCENT   share of the array to check per run, default 12
#   SNAPRAID_SCRUB_AGE_DAYS  only blocks not checked for this many days, default 10
#
# Status: /var/lib/pivault/snapraid-scrub-status.json    Log: /var/log/pivault-snapraid.log
# After a failed scrub: `snapraid status`, then `snapraid -e fix` repairs the blocks with errors.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source-path=SCRIPTDIR source=lib.sh
. "$SCRIPT_DIR/lib.sh"

load_env "${PIVAULT_BACKUP_ENV:-/etc/pivault/backup.env}"

COMPOSE_DIR=${COMPOSE_DIR:-/opt/pivault/deploy}
STORAGE_MODE=${PIVAULT_STORAGE_MODE:-$(env_get "$COMPOSE_DIR/.env" PIVAULT_STORAGE_MODE)}
if [ "${STORAGE_MODE:-pool}" != pool ]; then
  log "scrub: skipped (${STORAGE_MODE} mode, no SnapRAID array)"
  exit 0
fi
command -v snapraid >/dev/null 2>&1 || die "snapraid is not installed (run the Ansible snapraid role)"

STATE_DIR=${PIVAULT_STATE_DIR:-/var/lib/pivault}
SNAPRAID_LOG=${PIVAULT_SNAPRAID_LOG:-/var/log/pivault-snapraid.log}
LOCK_FILE=${PIVAULT_LOCK_FILE:-/run/lock/pivault-backup.lock}
SCRUB_STATUS="$STATE_DIR/snapraid-scrub-status.json"
PERCENT=${SNAPRAID_SCRUB_PERCENT:-12}
AGE_DAYS=${SNAPRAID_SCRUB_AGE_DAYS:-10}

if [ -t 1 ]; then
  exec > >(tee -a "$SNAPRAID_LOG") 2>&1
else
  exec >>"$SNAPRAID_LOG" 2>&1
fi

exec 9>"$LOCK_FILE"
if ! flock -w 7200 9; then
  log "scrub: a backup held the lock for more than 2 hours; giving up"
  exit 75
fi

finish() {
  local code=$?
  trap - EXIT
  if [ "$code" -eq 0 ]; then
    write_status "$SCRUB_STATUS" ok "scrubbed ${PERCENT}% of the array"
    log "== scrub done"
  else
    write_status "$SCRUB_STATUS" failed "snapraid scrub exited with code $code"
    log "== scrub FAILED (exit code $code)"
  fi
  exit "$code"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

write_status "$SCRUB_STATUS" running
log "== scrub start (${PERCENT}% of the array, blocks older than ${AGE_DAYS} days)"
snapraid scrub -p "$PERCENT" -o "$AGE_DAYS"
