#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
DESKTOP_DIR="$ROOT_DIR/desktop"

echo "Starting Wombat Watcher backend (http://127.0.0.1:8765)..."
"$BACKEND_DIR/.venv/bin/uvicorn" app.main:app --app-dir "$BACKEND_DIR" --host 127.0.0.1 --port 8765 &
BACKEND_PID=$!

cleanup() {
  echo "Stopping Wombat Watcher..."
  if [ -n "${VITE_PID:-}" ]; then
    kill "$VITE_PID" 2>/dev/null || true
  fi
  if [ -n "${BACKEND_PID:-}" ]; then
    kill "$BACKEND_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

BACKEND_READY=0
for i in $(seq 1 30); do
  if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    echo "Error: backend process exited before becoming ready." >&2
    exit 1
  fi
  if curl -fsS --noproxy '*' http://127.0.0.1:8765/healthz >/dev/null 2>&1; then
    echo "Backend ready."
    BACKEND_READY=1
    break
  fi
  sleep 0.4
done
if [ "$BACKEND_READY" -ne 1 ]; then
  echo "Error: backend failed to respond on http://127.0.0.1:8765/healthz within timeout." >&2
  exit 1
fi

echo "Starting Wombat Watcher desktop client..."
cd "$DESKTOP_DIR"
"$DESKTOP_DIR/node_modules/.bin/vite" --host 127.0.0.1 --port 5173 --strictPort &
VITE_PID=$!

VITE_READY=0
for i in $(seq 1 30); do
  if ! kill -0 "$VITE_PID" 2>/dev/null; then
    echo "Error: Vite dev server exited before becoming ready." >&2
    exit 1
  fi
  if curl -fsS --noproxy '*' http://127.0.0.1:5173 >/dev/null 2>&1; then
    echo "Vite dev server ready."
    VITE_READY=1
    break
  fi
  sleep 0.4
done
if [ "$VITE_READY" -ne 1 ]; then
  echo "Error: Vite dev server failed to respond on http://127.0.0.1:5173 within timeout." >&2
  exit 1
fi

NO_PROXY="127.0.0.1,localhost" no_proxy="127.0.0.1,localhost" WOMBAT_DEV_URL="http://127.0.0.1:5173" "$DESKTOP_DIR/node_modules/.bin/electron" .
