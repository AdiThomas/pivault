#!/usr/bin/env bash
# Nightly: dump the database, update SnapRAID parity, then restic to every configured repo.
# Cron (as root):  30 2 * * *  /opt/pivault/scripts/backup.sh >> /var/log/pivault-backup.log 2>&1
set -euo pipefail

STORAGE=${STORAGE:-/mnt/storage}
COMPOSE_DIR=${COMPOSE_DIR:-/opt/pivault/deploy}
DUMP_DIR="$STORAGE/pivault/db-dumps"
# Each repo needs RESTIC_PASSWORD in the env; B2 also needs B2_ACCOUNT_ID / B2_ACCOUNT_KEY.
REPOS=(${RESTIC_REPOS:-/mnt/backup/restic})

echo "== $(date -Is) backup start"
mkdir -p "$DUMP_DIR"
docker compose -f "$COMPOSE_DIR/docker-compose.yml" exec -T postgres \
  pg_dump -U pivault --format=custom pivault > "$DUMP_DIR/pivault-$(date +%F).dump"
find "$DUMP_DIR" -name '*.dump' -mtime +14 -delete

if command -v snapraid >/dev/null; then
  snapraid sync
fi

for repo in "${REPOS[@]}"; do
  echo "-- restic -> $repo"
  restic -r "$repo" backup "$STORAGE/pivault/originals" "$STORAGE/pivault/files" "$DUMP_DIR" \
    --exclude "$STORAGE/pivault/tmp" --tag nightly
  restic -r "$repo" forget --keep-daily 7 --keep-weekly 4 --keep-monthly 12 --prune
done
echo "== $(date -Is) backup done"
