#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
: "${PMT_OWNER_PASSWORD:?Set PMT_OWNER_PASSWORD before starting}"
exec python -m uvicorn service:app --host "${PMT_HOST:-127.0.0.1}" --port "${PMT_PORT:-8000}"
