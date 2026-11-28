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
