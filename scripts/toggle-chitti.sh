#!/usr/bin/env bash
PROJECT_DIR="$HOME/Projects/chitti-2.0-linux"
LOCK_FILE="/tmp/chitti-2.0.lock"

if [ -f "$LOCK_FILE" ]; then
    PID="$(cat "$LOCK_FILE" 2>/dev/null)"
    if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
        kill -TERM "$PID"
        exit 0
    fi
    rm -f "$LOCK_FILE"
fi

cd "$PROJECT_DIR" || exit 1
exec "$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/src/chitti.py" > /tmp/chitti-runtime.log 2>&1
