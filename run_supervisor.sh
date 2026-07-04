#!/usr/bin/env bash
set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$APP_DIR"
PORT=8501
HEALTH="/health"
CHECK_TIMEOUT=30

while true; do
  PID=$(ss -tlnp | grep ":${PORT} " | grep -o 'pid=[0-9]*' | head -n1 | cut -d= -f2 || true)
  if [ -n "${PID:-}" ] && kill -0 "$PID" 2>/dev/null; then
    kill -9 "$PID" 2>/dev/null || true
    sleep 1
  fi
  pkill -f "python $APP_DIR/main.py" 2>/dev/null || true
  sleep 1

  echo "$(date '+%F %T') starting app"
  python "$APP_DIR/main.py" &
  APP_PID=$!
  sleep 4

  READY=false
  for i in $(seq 1 "$CHECK_TIMEOUT"); do
    if curl -sf -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}${HEALTH}" | grep -q '^200$'; then
      READY=true
      echo "$(date '+%F %T') app healthy (pid=$APP_PID)"
      break
    fi
    sleep 1
  done

  if [ "$READY" = false ]; then
    echo "$(date '+%F %T') app failed to become healthy, restarting"
    kill -9 "$APP_PID" 2>/dev/null || true
    pkill -f "python $APP_DIR/main.py" 2>/dev/null || true
    sleep 2
    continue
  fi

  wait "$APP_PID" || true
  echo "$(date '+%F %T') app exited, restarting"
  sleep 2
done
