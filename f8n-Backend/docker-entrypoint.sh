#!/bin/sh
set -e

if [ "${SKIP_DB_MIGRATIONS:-0}" != "1" ]; then
  echo "Applying database migrations..."
  flask db upgrade
fi

exec gunicorn --worker-class eventlet -w 1 --timeout 120 --bind "0.0.0.0:${PORT:-8000}" wsgi:app
