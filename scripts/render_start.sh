#!/usr/bin/env bash
set -euo pipefail

: "${PORT:?Render PORT is required}"
: "${RENDER_EXTERNAL_HOSTNAME:?Render hostname is required}"
: "${DATABASE_URL:?Database configuration is required}"
: "${GENIE_CONFIRMATION_KEY:?Checkout key is required}"

export PYTHONUNBUFFERED=1
export GENIE_MCP_URL="http://127.0.0.1:${PORT}/mcp"

PYTHON=".venv/bin/python"

export MCP_ALLOWED_HOSTS="$("$PYTHON" -c 'import json, os; h = os.environ["RENDER_EXTERNAL_HOSTNAME"]; print(json.dumps(["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", h, h + ":*"]))')"

echo "Applying database migrations"
"$PYTHON" -m alembic upgrade head

worker_pid=""
api_pid=""

cleanup() {
    if [[ -n "$worker_pid" ]]; then
        kill "$worker_pid" 2>/dev/null || true
    fi
    if [[ -n "$api_pid" ]]; then
        kill "$api_pid" 2>/dev/null || true
    fi
    wait || true
}

trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

echo "Starting persistent order simulator"
"$PYTHON" -m backend.orders.worker --interval 2 &
worker_pid=$!

echo "Starting Twiggy Genie API and MCP server"
"$PYTHON" -m uvicorn backend.main:app \
    --host 0.0.0.0 \
    --port "$PORT" \
    --workers 1 &
api_pid=$!

wait -n "$worker_pid" "$api_pid"

echo "A required service exited unexpectedly"
exit 1
