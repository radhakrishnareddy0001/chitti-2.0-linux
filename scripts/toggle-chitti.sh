#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${CHITTI_HOME:-$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)}"
if [ -n "${XDG_RUNTIME_DIR:-}" ] && [ -d "$XDG_RUNTIME_DIR" ]; then
    RUNTIME_DIR="$XDG_RUNTIME_DIR/chitti-2.0"
else
    RUNTIME_DIR="$HOME/.local/state/chitti"
fi

if [ -L "$RUNTIME_DIR" ]; then
    exit 1
fi
if [ ! -d "$RUNTIME_DIR" ]; then
    (umask 077; mkdir -p "$RUNTIME_DIR")
fi
[ -O "$RUNTIME_DIR" ] || exit 1
chmod 700 "$RUNTIME_DIR"

LOCK_FILE="$RUNTIME_DIR/chitti.lock"
RUNTIME_LOG="$RUNTIME_DIR/runtime.log"
if [ -L "$RUNTIME_LOG" ]; then
    exit 1
fi

if [ -f "$LOCK_FILE" ] && [ ! -L "$LOCK_FILE" ]; then
    PID="$(tr -d "[:space:]" < "$LOCK_FILE" 2>/dev/null || true)"
    if [[ "$PID" =~ ^[0-9]+$ ]] && kill -0 "$PID" 2>/dev/null; then
        if grep -qazxF -e "$PROJECT_DIR/src/chitti.py" -e "src/chitti.py" "/proc/$PID/cmdline" 2>/dev/null; then
            kill -TERM "$PID"
            exit 0
        fi
    fi
fi

(umask 077; : > "$RUNTIME_LOG")

cd "$PROJECT_DIR"
exec "$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/src/chitti.py" > "$RUNTIME_LOG" 2>&1
