#!/bin/sh
# Container entrypoint for both the API and the worker (same image).
# Applies database migrations, then replaces itself with the real command.
set -eu

# The API container migrates; set PIVAULT_RUN_MIGRATIONS=false on the worker so two
# containers never race to apply the same migration.
if [ "${PIVAULT_RUN_MIGRATIONS:-true}" = "true" ]; then
    alembic upgrade head
fi

exec "$@"
