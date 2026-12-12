#!/bin/sh
# Container entrypoint.
#   docker_entrypoint.sh migrate   -> run database migrations, fail fast
#   docker_entrypoint.sh <cmd...>  -> exec the given command (backend)
set -eu

if [ "${1:-}" = "migrate" ]; then
    shift
    exec python -m alembic upgrade head "$@"
fi

exec "$@"
