#!/usr/bin/env bash
# PiVault nightly backup: database dump -> SnapRAID parity sync -> restic to every repository.
#
# Usage:  sudo /opt/pivault/scripts/backup.sh
#   Runs from pivault-backup.timer (02:30, installed by the Ansible `pivault` role) and from the
#   pi-agent "run backup" action. Runs cannot overlap (flock); a second run exits with code 75.
#
# Steps (a failed step never stops the later ones; the exit code is non-zero if any step failed):
#   1. pg_dump (custom format) into $STORAGE/pivault/db-dumps, dumps older than 14 days removed.
#   2. pool mode only: `snapraid diff`, then `snapraid sync`. If more than SNAPRAID_DELETE_THRESHOLD files have
#      disappeared since the last sync, the sync is SKIPPED with a warning: syncing would make
#      parity forget those files, so a mass deletion should be looked at by a human first.
#      This is the only place the nightly sync happens. In sdcard mode (no SSDs yet) this step
#      is skipped and logged; it is not a failure.
#   3. restic backup + forget (7 daily / 4 weekly / 12 monthly) + prune for each RESTIC_REPOS entry.
#
# Configuration: /etc/pivault/backup.env (mode 0600), or the environment:
#   RESTIC_REPOS                space-separated repositories, e.g. "/mnt/usb/restic b2:bucket:pivault"
#   RESTIC_PASSWORD             (or RESTIC_PASSWORD_FILE) one password for all repositories
#   B2_ACCOUNT_ID, B2_ACCOUNT_KEY   for b2: repositories
#   SNAPRAID_DELETE_THRESHOLD   default 50
#   DUMP_KEEP_DAYS              default 14
#   COMPOSE_DIR                 default /opt/pivault/deploy
#   STORAGE                     default: STORAGE_PATH from $COMPOSE_DIR/.env, else /mnt/storage
#   PIVAULT_STORAGE_MODE        sdcard|pool, default: from $COMPOSE_DIR/.env, else pool
#
# Status for the Pi tab in the app (read by pi-agent):
#   /var/lib/pivault/backup-status.json and /var/lib/pivault/snapraid-status.json
#   {"last_run_at": ISO8601, "last_status": "ok"|"failed"|"running", "message": "..."}
# Log: /var/log/pivault-backup.log (SnapRAID output: /var/log/pivault-snapraid.log)
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source-path=SCRIPTDIR source=lib.sh
. "$SCRIPT_DIR/lib.sh"

load_env "${PIVAULT_BACKUP_ENV:-/etc/pivault/backup.env}"

COMPOSE_DIR=${COMPOSE_DIR:-/opt/pivault/deploy}
STORAGE=${STORAGE:-$(env_get "$COMPOSE_DIR/.env" STORAGE_PATH)}
STORAGE=${STORAGE:-/mnt/storage}
STORAGE_MODE=${PIVAULT_STORAGE_MODE:-$(env_get "$COMPOSE_DIR/.env" PIVAULT_STORAGE_MODE)}
STORAGE_MODE=${STORAGE_MODE:-pool}
STATE_DIR=${PIVAULT_STATE_DIR:-/var/lib/pivault}
LOG_FILE=${PIVAULT_BACKUP_LOG:-/var/log/pivault-backup.log}
SNAPRAID_LOG=${PIVAULT_SNAPRAID_LOG:-/var/log/pivault-snapraid.log}
LOCK_FILE=${PIVAULT_LOCK_FILE:-/run/lock/pivault-backup.lock}
SNAPRAID_DELETE_THRESHOLD=${SNAPRAID_DELETE_THRESHOLD:-50}
DUMP_KEEP_DAYS=${DUMP_KEEP_DAYS:-14}
DUMP_DIR="$STORAGE/pivault/db-dumps"
BACKUP_STATUS="$STATE_DIR/backup-status.json"
SNAPRAID_STATUS="$STATE_DIR/snapraid-status.json"
export RESTIC_CACHE_DIR=${RESTIC_CACHE_DIR:-/var/cache/pivault-restic}
read -r -a REPOS <<<"${RESTIC_REPOS:-}"

# Everything goes to the log file; on a terminal it is shown as well.
if [ -t 1 ]; then
  exec > >(tee -a "$LOG_FILE") 2>&1
else
  exec >>"$LOG_FILE" 2>&1
fi

# One run at a time. Taken before the status file is touched, so a second invocation cannot
# overwrite the "running" state of the first.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  log "another backup is already running; exiting"
  exit 75
fi

failures=()
warnings=()

finish() {
  local code=$?
  trap - EXIT
  local message=""
  if [ ${#warnings[@]} -gt 0 ]; then
    message="warnings: $(IFS=';'; printf '%s' "${warnings[*]}")"
  fi
  if [ "$code" -eq 0 ] && [ ${#failures[@]} -eq 0 ]; then
    write_status "$BACKUP_STATUS" ok "$message"
    log "== backup done${message:+ ($message)}"
  else
    [ "$code" -ne 0 ] || code=1
    if [ ${#failures[@]} -gt 0 ]; then
      message="failed: $(IFS=';'; printf '%s' "${failures[*]}")${message:+ | $message}"
    else
      message="aborted with exit code $code${message:+ | $message}"
    fi
    write_status "$BACKUP_STATUS" failed "$message"
    log "== backup FAILED ($message)"
  fi
  exit "$code"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---- 1. database dump --------------------------------------------------------------------------
dump_database() {
  local out tmp
  out="$DUMP_DIR/pivault-$(date +%F).dump"
  tmp="$out.partial"
  mkdir -p "$DUMP_DIR" || return 1
  # A dump only gets its final name once pg_dump has succeeded, so restic never ships a torn one.
  if ! (cd "$COMPOSE_DIR" && docker compose exec -T postgres \
    pg_dump -U pivault --format=custom pivault) >"$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  if [ ! -s "$tmp" ]; then
    rm -f "$tmp"
    return 1
  fi
  mv -f "$tmp" "$out" || return 1
  log "   wrote $out ($(du -h "$out" | cut -f1))"
  find "$DUMP_DIR" -maxdepth 1 -type f \( -name '*.dump' -o -name '*.partial' \) \
    -mtime +"$DUMP_KEEP_DAYS" -delete || return 1
}

# ---- 2. SnapRAID -------------------------------------------------------------------------------
# Sets snapraid_note for the status file. Returns 0 = ok, 1 = failed, 2 = sync skipped (warning).
snapraid_note=""
snapraid_step() {
  local rc=0 removed
  {
    printf '\n== %s snapraid diff\n' "$(date -Is)"
  } >>"$SNAPRAID_LOG"
  local diff_out
  # Exit codes of `snapraid diff`: 0 = nothing to do, 2 = sync needed, anything else = error.
  diff_out=$(snapraid diff 2>&1) || rc=$?
  printf '%s\n' "$diff_out" | tail -n 40 >>"$SNAPRAID_LOG"
  if [ "$rc" -eq 0 ]; then
    snapraid_note="no changes"
    log "   no changes since the last sync"
    return 0
  fi
  if [ "$rc" -ne 2 ]; then
    snapraid_note="snapraid diff failed with exit code $rc"
    return 1
  fi
  removed=$(printf '%s\n' "$diff_out" | awk '$2 == "removed" && $1 ~ /^[0-9]+$/ { n = $1 } END { print n }')
  if [ -z "$removed" ]; then
    snapraid_note="could not read the removed-file count from snapraid diff"
    return 1
  fi
  if [ "$removed" -gt "$SNAPRAID_DELETE_THRESHOLD" ]; then
    snapraid_note="sync skipped: $removed files removed (threshold $SNAPRAID_DELETE_THRESHOLD)"
    printf '%s\n' "$snapraid_note" >>"$SNAPRAID_LOG"
    return 2
  fi
  log "   $removed files removed (threshold $SNAPRAID_DELETE_THRESHOLD); syncing"
  printf '\n== %s snapraid sync\n' "$(date -Is)" >>"$SNAPRAID_LOG"
  if ! snapraid sync >>"$SNAPRAID_LOG" 2>&1; then
    snapraid_note="snapraid sync failed"
    return 1
  fi
  snapraid_note="synced ($removed removed)"
}

# ---- 3. restic ---------------------------------------------------------------------------------
restic_repo() {
  local repo=$1
  restic -r "$repo" backup \
    "$STORAGE/pivault/originals" "$STORAGE/pivault/files" "$DUMP_DIR" \
    --exclude "$STORAGE/pivault/tmp" --exclude '*.partial' --tag nightly || return 1
  restic -r "$repo" forget --tag nightly \
    --keep-daily 7 --keep-weekly 4 --keep-monthly 12 --prune || return 1
}

# ---- run ---------------------------------------------------------------------------------------
write_status "$BACKUP_STATUS" running
log "== backup start (storage $STORAGE, $STORAGE_MODE mode)"

# Never back up an empty directory: forget/prune would slowly age the good snapshots out.
if [ "$STORAGE_MODE" = pool ] && ! mountpoint -q "$STORAGE"; then
  failures+=("$STORAGE is not mounted")
  exit 1
fi
if [ ! -d "$STORAGE/pivault/originals" ]; then
  failures+=("$STORAGE/pivault/originals does not exist")
  exit 1
fi

log "-- database dump"
if ! dump_database; then
  log "   database dump FAILED"
  failures+=("database dump")
fi

if [ "$STORAGE_MODE" != pool ]; then
  log "-- snapraid: skipped ($STORAGE_MODE mode, no parity disk yet)"
elif ! command -v snapraid >/dev/null 2>&1; then
  log "-- snapraid is not installed (pool mode needs it: run the Ansible snapraid role)"
  failures+=("snapraid missing")
  write_status "$SNAPRAID_STATUS" failed "snapraid is not installed"
else
  log "-- snapraid (details in $SNAPRAID_LOG)"
  write_status "$SNAPRAID_STATUS" running
  snap_rc=0
  snapraid_step || snap_rc=$?
  case "$snap_rc" in
    0) write_status "$SNAPRAID_STATUS" ok "$snapraid_note" ;;
    2)
      log "   WARNING: $snapraid_note"
      log "   check what was deleted (snapraid diff), then run: snapraid sync"
      warnings+=("snapraid $snapraid_note")
      write_status "$SNAPRAID_STATUS" failed "$snapraid_note"
      ;;
    *)
      log "   snapraid FAILED: $snapraid_note"
      failures+=("snapraid")
      write_status "$SNAPRAID_STATUS" failed "$snapraid_note"
      ;;
  esac
fi

if [ ${#REPOS[@]} -eq 0 ]; then
  log "-- WARNING: RESTIC_REPOS is empty; nothing was backed up off the array"
  warnings+=("no restic repository configured")
elif ! command -v restic >/dev/null 2>&1; then
  log "-- restic is not installed"
  failures+=("restic missing")
else
  for repo in "${REPOS[@]}"; do
    log "-- restic -> $repo"
    if ! restic_repo "$repo"; then
      log "   restic FAILED for $repo"
      failures+=("restic $repo")
    fi
  done
fi

[ ${#failures[@]} -eq 0 ] || exit 1
