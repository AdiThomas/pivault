#!/usr/bin/env bash
# Shared helpers for the PiVault ops scripts. Not executable on its own:
#   source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

# log MESSAGE... : timestamped line on stdout.
log() { printf '%s %s\n' "$(date -Is)" "$*"; }

# load_env FILE : export every KEY=value from FILE (shell syntax). A missing file is fine.
load_env() {
  local file=$1
  if [ -r "$file" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$file"
    set +a
  fi
}

# json_escape STRING : escape backslashes, quotes and control characters for a JSON string.
json_escape() {
  local s=$1
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/ }
  s=${s//$'\t'/ }
  printf '%s' "$s"
}

# write_status FILE STATUS [MESSAGE] : atomically write the JSON the pi-agent reads:
#   {"last_run_at": ISO8601, "last_status": "ok"|"failed"|"running", "message": "..."}
write_status() {
  local file=$1 status=$2 message=${3:-} tmp
  mkdir -p "$(dirname "$file")"
  tmp=$(mktemp "$file.XXXXXX")
  printf '{"last_run_at": "%s", "last_status": "%s", "message": "%s"}\n' \
    "$(date -Is)" "$status" "$(json_escape "$message")" >"$tmp"
  chmod 0644 "$tmp"
  mv -f "$tmp" "$file"
}

# die MESSAGE... : print to stderr and exit 1.
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# need_root : exit unless running as root.
need_root() { [ "$(id -u)" -eq 0 ] || die "run this with sudo"; }

# env_get FILE KEY : print the value of KEY in a KEY=value file (surrounding quotes removed).
# Never sources the file. Prints nothing when the key or the file is missing.
env_get() {
  local file=$1 key=$2
  [ -r "$file" ] || return 0
  K=$key awk '
    BEGIN { k = ENVIRON["K"] "=" }
    index($0, k) == 1 {
      v = substr($0, length(k) + 1)
      if (v ~ /^'\''.*'\''$/ || v ~ /^".*"$/) v = substr(v, 2, length(v) - 2)
      val = v
    }
    END { printf "%s", val }
  ' "$file"
}

# env_set FILE KEY VALUE : replace KEY=... in FILE or append it; keeps mode and owner.
# VALUE is written verbatim (quote it yourself if it needs quotes). No sed: any byte is safe.
env_set() {
  local file=$1 key=$2 value=$3 tmp
  tmp=$(mktemp "$file.XXXXXX")
  K=$key V=$value awk '
    BEGIN { k = ENVIRON["K"]; v = ENVIRON["V"]; done = 0 }
    index($0, k "=") == 1 { if (!done) print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }
  ' "$file" >"$tmp"
  chmod --reference="$file" "$tmp"
  chown --reference="$file" "$tmp" 2>/dev/null || true
  mv -f "$tmp" "$file"
}

# compose_health SERVICE : health of a Compose service in the current directory
# (healthy / unhealthy / starting / running / exited / missing).
compose_health() {
  local cid
  cid=$(docker compose ps -q "$1" 2>/dev/null | head -n 1)
  [ -n "$cid" ] || { echo missing; return 0; }
  docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
    "$cid" 2>/dev/null || echo missing
}

# wait_healthy TIMEOUT SERVICE... : wait until every SERVICE is healthy (run from deploy/).
wait_healthy() {
  local timeout=$1 deadline svc status all
  shift
  deadline=$((SECONDS + timeout))
  while :; do
    all=1
    for svc in "$@"; do
      status=$(compose_health "$svc")
      [ "$status" = healthy ] || all=0
    done
    [ "$all" -eq 1 ] && return 0
    if [ "$SECONDS" -ge "$deadline" ]; then
      for svc in "$@"; do log "   $svc: $(compose_health "$svc")"; done
      return 1
    fi
    sleep 5
  done
}
