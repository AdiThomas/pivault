#!/usr/bin/env bash
# Restore drill: a backup that has never been restored is only a hope.
# Restores a random sample of originals from the newest restic snapshot into a temp dir and
# compares each file's SHA-256 with assets.sha256 in the database (looked up by storage_path).
#
# Usage:  sudo /opt/pivault/scripts/restore-test.sh [-n COUNT] [-r REPO]
#   -n COUNT   files to sample (default 20)
#   -r REPO    restic repository (default: the first entry of RESTIC_REPOS)
#
# Reads /etc/pivault/backup.env like backup.sh (RESTIC_REPOS, RESTIC_PASSWORD, B2_* ...).
# Environment: COMPOSE_DIR (default /opt/pivault/deploy), STORAGE (default: STORAGE_PATH from
#   $COMPOSE_DIR/.env, else /mnt/storage; must be the path the backup was taken from),
#   RESTORE_TMP_BASE (default $STORAGE/pivault/tmp, which SnapRAID and restic both skip).
#
# Exit code: 0 = every sampled file matched; 1 = a mismatch, a file that did not restore, or
# nothing could be verified; 2 = usage or setup error. The temp dir is always removed.
# A file that is in the snapshot but no longer in the database (deleted since the backup) is
# reported as skipped, not as a failure.
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source-path=SCRIPTDIR source=lib.sh
. "$SCRIPT_DIR/lib.sh"

usage() { sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; }

load_env "${PIVAULT_BACKUP_ENV:-/etc/pivault/backup.env}"

COMPOSE_DIR=${COMPOSE_DIR:-/opt/pivault/deploy}
STORAGE=${STORAGE:-$(env_get "$COMPOSE_DIR/.env" STORAGE_PATH)}
STORAGE=${STORAGE:-/mnt/storage}
export RESTIC_CACHE_DIR=${RESTIC_CACHE_DIR:-/var/cache/pivault-restic}
COUNT=20
read -r -a REPOS <<<"${RESTIC_REPOS:-}"
REPO=${REPOS[0]:-}

while getopts ':n:r:h' opt; do
  case "$opt" in
    n) COUNT=$OPTARG ;;
    r) REPO=$OPTARG ;;
    h) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done

case "$COUNT" in
  '' | *[!0-9]* | 0) echo "COUNT must be a positive number" >&2; exit 2 ;;
esac
if [ -z "$REPO" ]; then
  echo "no repository: pass -r REPO or set RESTIC_REPOS in /etc/pivault/backup.env" >&2
  exit 2
fi

ORIGINALS="$STORAGE/pivault/originals"
TMP_BASE=${RESTORE_TMP_BASE:-$STORAGE/pivault/tmp}
[ -d "$TMP_BASE" ] || TMP_BASE=${TMPDIR:-/tmp}

workdir=""
cleanup() { [ -z "$workdir" ] || rm -rf "$workdir"; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
workdir=$(mktemp -d "$TMP_BASE/restore-test.XXXXXX")

log "repository: $REPO"
log "listing originals in the newest snapshot"
# `ls --long` prints one line per entry, regular files start with "-". The path is everything
# from the storage prefix on (the server picks these names: no spaces, no newlines).
restic -r "$REPO" ls --long latest "$ORIGINALS" >"$workdir/listing"
awk -v prefix="$ORIGINALS/" '
  $1 ~ /^-/ { i = index($0, prefix); if (i > 0) print substr($0, i) }
' "$workdir/listing" >"$workdir/all"

total=$(wc -l <"$workdir/all")
if [ "$total" -eq 0 ]; then
  log "FAIL: the newest snapshot contains no originals under $ORIGINALS"
  exit 1
fi
shuf -n "$COUNT" "$workdir/all" >"$workdir/sample"
mapfile -t sample <"$workdir/sample"
log "snapshot holds $total originals; restoring ${#sample[@]}"

include_args=()
for path in "${sample[@]}"; do
  include_args+=(--include "$path")
done
restic -r "$REPO" restore latest --target "$workdir/restore" "${include_args[@]}" >/dev/null

# One query for the whole sample. Paths are interpolated into SQL, so anything that is not a
# plain server-generated path is refused instead of quoted.
in_list=""
for path in "${sample[@]}"; do
  rel=${path#"$STORAGE/"}
  if [[ ! $rel =~ ^[A-Za-z0-9._/-]+$ ]]; then
    log "FAIL: unexpected characters in path: $path"
    exit 1
  fi
  in_list+="${in_list:+,}'$rel'"
done
(cd "$COMPOSE_DIR" && docker compose exec -T postgres \
  psql -U pivault -d pivault -At -F '|' -v ON_ERROR_STOP=1 \
  -c "SELECT storage_path, sha256 FROM assets WHERE storage_path IN ($in_list)") >"$workdir/db"

declare -A expected=()
while IFS='|' read -r db_path db_hash; do
  [ -n "$db_path" ] && expected[$db_path]=$db_hash
done <"$workdir/db"

passed=0 failed=0 skipped=0
for path in "${sample[@]}"; do
  rel=${path#"$STORAGE/"}
  restored="$workdir/restore$path"
  want=${expected[$rel]:-}
  if [ ! -f "$restored" ]; then
    printf 'FAIL  %s  (not restored)\n' "$rel"
    failed=$((failed + 1))
  elif [ -z "$want" ]; then
    printf 'SKIP  %s  (no row in assets; deleted since the backup?)\n' "$rel"
    skipped=$((skipped + 1))
  else
    got=$(sha256sum "$restored" | cut -d' ' -f1)
    if [ "$got" = "$want" ]; then
      printf 'PASS  %s\n' "$rel"
      passed=$((passed + 1))
    else
      printf 'FAIL  %s  (sha256 %s, database says %s)\n' "$rel" "$got" "$want"
      failed=$((failed + 1))
    fi
  fi
done

echo
echo "restore test: $passed passed, $failed failed, $skipped skipped (sample of ${#sample[@]} from $total)"
if [ "$failed" -gt 0 ]; then
  exit 1
fi
if [ "$passed" -eq 0 ]; then
  echo "nothing could be verified against the database" >&2
  exit 1
fi
