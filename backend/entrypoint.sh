#!/bin/sh
# Container entrypoint for both the API and the worker (same image).
# Applies database migrations, then replaces itself with the real command.
set -eu

# The API container migrates; set PIVAULT_RUN_MIGRATIONS=false on the worker so two
# containers never race to apply the same migration. Anything other than "false"/"0"/"no"
# migrates, so a typo fails safe (the migration is idempotent).
case "$(printf '%s' "${PIVAULT_RUN_MIGRATIONS:-true}" | tr '[:upper:]' '[:lower:]')" in
    false | 0 | no | off)
        echo "entrypoint: skipping migrations (PIVAULT_RUN_MIGRATIONS=${PIVAULT_RUN_MIGRATIONS})"
        ;;
    *)
        echo "entrypoint: alembic upgrade head"
        alembic upgrade head
        ;;
esac

# No command given (e.g. `docker run image` with CMD overridden to nothing): serve the API.
# --forwarded-allow-ips='*' is safe only because port 8000 is never published: the sole peer
# that can reach it is Caddy on the Docker network (see the Dockerfile).
if [ "$#" -eq 0 ]; then
    set -- uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'
fi

exec "$@"
