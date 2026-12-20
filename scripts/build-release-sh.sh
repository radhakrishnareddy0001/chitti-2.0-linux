#!/usr/bin/env bash
set -euo pipefail

TAG="${1:-v0.5.1}"
if ! [[ "$TAG" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "ERROR: Invalid tag/ref name: $TAG" >&2
    exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if ! git rev-parse -q --verify "refs/tags/${TAG}" >/dev/null; then
    echo "ERROR: Git tag '${TAG}' not found. Commit and tag '${TAG}' first (or pass a tag name)." >&2
    exit 1
fi

mkdir -p dist
TMP_BUILD="$(mktemp -d)"
cleanup() { rm -rf "$TMP_BUILD"; }
trap cleanup EXIT

PAYLOAD="${TMP_BUILD}/payload.tar.gz"
STUB="${TMP_BUILD}/stub.sh"
OUT_NAME="chitti-2.0-${TAG}.sh"
OUT_FILE="dist/${OUT_NAME}"
SHA_FILE="dist/${OUT_NAME}.sha256"

# Extract only committed tracked files from the tag (excludes .bak, __pycache__, .git, logs)
git archive --format=tar --prefix="chitti-2.0-linux/" "$TAG" | tar -x -C "$TMP_BUILD"

# Replace hardcoded PROJECT_DIR in packaged toggle-chitti.sh so any install path works
TOGGLE_FILE="${TMP_BUILD}/chitti-2.0-linux/scripts/toggle-chitti.sh"
if [ -f "$TOGGLE_FILE" ] && grep -q '^PROJECT_DIR="\$HOME/Projects/chitti-2\.0-linux"[[:space:]]*$' "$TOGGLE_FILE"; then
    sed -i 's|^PROJECT_DIR="\$HOME/Projects/chitti-2\.0-linux"[[:space:]]*$|PROJECT_DIR="${CHITTI_HOME:-$(cd "$(dirname "$(readlink -f "$0")")/.." \&\& pwd)}"|' "$TOGGLE_FILE"
    echo "==> Patched hardcoded PROJECT_DIR in packaged scripts/toggle-chitti.sh"
fi

tar -czf "$PAYLOAD" -C "$TMP_BUILD" "chitti-2.0-linux"

cat > "$STUB" <<'STUB_EOF'
#!/usr/bin/env bash
set -euo pipefail

VERSION="__VERSION__"
INSTALL_DIR="${CHITTI_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/chitti-2.0-linux}"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
MODE="install"
EXTRACT_TMP=""

cleanup() {
    if [ -n "${EXTRACT_TMP:-}" ] && [ -d "$EXTRACT_TMP" ]; then
        rm -rf "$EXTRACT_TMP"
    fi
}
trap cleanup EXIT

usage() {
    cat <<EOF
Chitti 2.0 (${VERSION}) — Self-Extracting Linux Wrapper

Usage: $(basename "$0") [options]

Modes:
  --install         Extract to install dir, check deps, create launchers (default)
  --run             Run Chitti directly (uses installed dir, or temp dir if not installed)
  --demo-hud        Run the liquid-drop glass HUD demo (no install needed)
  --extract-only    Extract files to --dir without creating launchers
  --check           Check Arch/CachyOS runtime dependencies only
  --print-hypr      Print ~/.config/caelestia/hypr-user.lua snippet for this install path
  --uninstall       Remove ~/.local/bin launcher wrappers (keeps data/state intact)
  --help            Show this help

Options:
  --dir <path>      Override install/extract directory
                    (default: ${INSTALL_DIR})
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --install)      MODE="install"; shift ;;
        --run)          MODE="run"; shift ;;
        --demo-hud)     MODE="demo-hud"; shift ;;
        --extract-only) MODE="extract-only"; shift ;;
        --check)        MODE="check"; shift ;;
        --print-hypr)   MODE="print-hypr"; shift ;;
        --uninstall)    MODE="uninstall"; shift ;;
        --dir)
            if [ $# -lt 2 ]; then
                echo "ERROR: --dir requires a path." >&2
                exit 1
            fi
            INSTALL_DIR="$2"
            shift 2
            ;;
        --dir=*)
            INSTALL_DIR="${1#*=}"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "ERROR: Unknown option: $1" >&2
            usage >&2
            exit 1
            ;;
    esac
done

check_deps() {
    local missing_cmds=()
    for cmd in hyprctl grim wtype ollama pw-play; do
        if ! command -v "$cmd" >/dev/null 2>&1; then
            missing_cmds+=("$cmd")
        fi
    done

    local has_wlrctl=1
    if ! command -v wlrctl >/dev/null 2>&1; then
        has_wlrctl=0
    fi

    local has_gtk=1
    if [ -x /usr/bin/python ]; then
        if ! /usr/bin/python -c 'from ctypes import CDLL; CDLL("libgtk4-layer-shell.so"); import cairo, gi; gi.require_version("Gtk","4.0"); gi.require_version("Gtk4LayerShell","1.0")' >/dev/null 2>&1; then
            has_gtk=0
        fi
    else
        has_gtk=0
    fi

    local has_polkit_agent=1
    if ! command -v hyprpolkitagent >/dev/null 2>&1 && [ ! -e /usr/lib/hyprpolkitagent/hyprpolkitagent ]; then
        has_polkit_agent=0
    fi

    echo "==> Dependency check"
    if [ "${#missing_cmds[@]}" -eq 0 ] && [ "$has_gtk" -eq 1 ] && [ "$has_wlrctl" -eq 1 ] && [ "$has_polkit_agent" -eq 1 ]; then
        echo "    [OK] Core tools, GTK4 layer-shell bindings, wlrctl, and hyprpolkitagent detected."
        return 0
    fi

    [ "${#missing_cmds[@]}" -gt 0 ] && echo "    [MISSING] Commands: ${missing_cmds[*]}"
    [ "$has_gtk" -eq 0 ] && echo "    [MISSING] /usr/bin/python GTK4/Cairo/gtk4-layer-shell bindings"
    [ "$has_wlrctl" -eq 0 ] && echo "    [MISSING] wlrctl (AUR package)"
    [ "$has_polkit_agent" -eq 0 ] && echo "    [MISSING] hyprpolkitagent"

    echo "    Arch/CachyOS packages (Extra): sudo pacman -S gtk4 gtk4-layer-shell python-gobject python-cairo grim wtype ollama pipewire hyprpolkitagent uv"
    [ "$has_wlrctl" -eq 0 ] && echo "    AUR package: paru -S wlrctl"
    return 0
}

print_hypr_snippet() {
    local target="$1"
    local toggle_path="${target}/scripts/toggle-chitti.sh"
    cat <<EOF
-- Chitti 2.0 (${VERSION}) — add to ~/.config/caelestia/hypr-user.lua
hl.on("hyprland.start", function()
    hl.exec_cmd("systemctl --user start hyprpolkitagent")
end)

hl.layer_rule({
    match = { namespace = "chitti-hud" },
    blur = true,
    ignore_alpha = 0.2,
    no_anim = true,
})

hl.layer_rule({
    match = { namespace = "chitti-glow" },
    blur = false,
    no_anim = true,
})

hl.bind(
    "SUPER + ALT + C",
    hl.dsp.exec_cmd("${toggle_path}"),
    { description = "Toggle Chitti 2.0 Voice Assistant" }
)
EOF
}

extract_payload() {
    local dest="$1"
    local archive_line
    archive_line="$(awk '/^__ARCHIVE_BELOW__$/ {print NR + 1; exit 0; }' "$0")"
    if [ -z "$archive_line" ]; then
        echo "ERROR: Corrupt wrapper — __ARCHIVE_BELOW__ marker not found." >&2
        exit 1
    fi
    EXTRACT_TMP="$(mktemp -d)"
    tail -n +"$archive_line" "$0" | tar -xzf - -C "$EXTRACT_TMP"
    if [ ! -d "${EXTRACT_TMP}/chitti-2.0-linux" ]; then
        echo "ERROR: Archive did not contain expected chitti-2.0-linux/ directory." >&2
        exit 1
    fi
    if [ -e "$dest" ]; then
        local backup="${dest}.bak.$(date +%Y%m%d-%H%M%S)"
        echo "==> Existing directory found; backing up to ${backup}"
        mv "$dest" "$backup"
    fi
    mkdir -p "$dest"
    cp -a "${EXTRACT_TMP}/chitti-2.0-linux/." "$dest/"
    for f in "$dest"/scripts/*.sh "$dest"/src/hud.py "$dest"/src/chitti.py; do
        [ -f "$f" ] && chmod +x "$f"
    done
    rm -rf "$EXTRACT_TMP"
    EXTRACT_TMP=""
}

if [ "$MODE" = "check" ]; then
    check_deps
    exit 0
fi

if [ "$MODE" = "print-hypr" ]; then
    print_hypr_snippet "$INSTALL_DIR"
    exit 0
fi

if [ "$MODE" = "uninstall" ]; then
    rm -f "${BIN_DIR}/chitti-2.0" "${BIN_DIR}/chitti-2.0-toggle"
    echo "==> Removed launchers in ${BIN_DIR}."
    echo "    App files (delete manually if desired): ${INSTALL_DIR}"
    echo "    User memory/state preserved at: ${XDG_STATE_HOME:-$HOME/.local/state}/chitti"
    exit 0
fi

if [ "$MODE" = "demo-hud" ]; then
    if [ -f "${INSTALL_DIR}/src/hud.py" ]; then
        exec /usr/bin/python "${INSTALL_DIR}/src/hud.py" --demo
    fi
    archive_line="$(awk '/^__ARCHIVE_BELOW__$/ {print NR + 1; exit 0; }' "$0")"
    EXTRACT_TMP="$(mktemp -d)"
    tail -n +"$archive_line" "$0" | tar -xzf - -C "$EXTRACT_TMP"
    /usr/bin/python "${EXTRACT_TMP}/chitti-2.0-linux/src/hud.py" --demo
    exit 0
fi

if [ "$MODE" = "run" ]; then
    if [ -x "${INSTALL_DIR}/.venv/bin/python" ] && [ -f "${INSTALL_DIR}/src/chitti.py" ]; then
        export CHITTI_HOME="$INSTALL_DIR"
        cd "$INSTALL_DIR"
        exec "${INSTALL_DIR}/.venv/bin/python" "${INSTALL_DIR}/src/chitti.py"
    elif [ -f "${INSTALL_DIR}/src/chitti.py" ]; then
        echo "ERROR: Python virtualenv not found at ${INSTALL_DIR}/.venv/bin/python." >&2
        echo "       Create it first (for example: cd ${INSTALL_DIR} && python -m venv .venv && .venv/bin/pip install numpy ollama sounddevice faster-whisper pillow piper-tts)." >&2
        exit 1
    fi
    archive_line="$(awk '/^__ARCHIVE_BELOW__$/ {print NR + 1; exit 0; }' "$0")"
    EXTRACT_TMP="$(mktemp -d)"
    tail -n +"$archive_line" "$0" | tar -xzf - -C "$EXTRACT_TMP"
    export CHITTI_HOME="${EXTRACT_TMP}/chitti-2.0-linux"
    if [ -f "${CHITTI_HOME}/scripts/chitti.sh" ]; then
        bash "${CHITTI_HOME}/scripts/chitti.sh"
    else
        /usr/bin/python "${CHITTI_HOME}/src/chitti.py"
    fi
    exit 0
fi

echo "==> Installing Chitti 2.0 (${VERSION}) to ${INSTALL_DIR}"
extract_payload "$INSTALL_DIR"

if [ "$MODE" = "extract-only" ]; then
    echo "==> Extracted cleanly to ${INSTALL_DIR}"
    exit 0
fi

if [ -x /usr/bin/python ]; then
    /usr/bin/python -m py_compile "$INSTALL_DIR"/src/*.py
    echo "    [OK] Python bytecode syntax check passed."
fi

mkdir -p "$BIN_DIR"
escaped_dir="$(printf '%q' "$INSTALL_DIR")"

cat > "${BIN_DIR}/chitti-2.0" <<EOF
#!/usr/bin/env bash
set -euo pipefail
APP_DIR=${escaped_dir}
export CHITTI_HOME="\${APP_DIR}"
cd "\${APP_DIR}"
if [ -x "\${APP_DIR}/.venv/bin/python" ]; then
    exec "\${APP_DIR}/.venv/bin/python" "\${APP_DIR}/src/chitti.py" "\$@"
fi
echo "ERROR: Python virtualenv not found at \${APP_DIR}/.venv/bin/python." >&2
echo "       Set up .venv inside \${APP_DIR} first." >&2
exit 1
EOF
chmod +x "${BIN_DIR}/chitti-2.0"

if [ -f "${INSTALL_DIR}/scripts/toggle-chitti.sh" ]; then
    cat > "${BIN_DIR}/chitti-2.0-toggle" <<EOF
#!/usr/bin/env bash
set -euo pipefail
APP_DIR=${escaped_dir}
export CHITTI_HOME="\${APP_DIR}"
exec bash "\${APP_DIR}/scripts/toggle-chitti.sh" "\$@"
EOF
    chmod +x "${BIN_DIR}/chitti-2.0-toggle"
fi

echo "    [OK] Installed launcher: ${BIN_DIR}/chitti-2.0"
[ -f "${BIN_DIR}/chitti-2.0-toggle" ] && echo "    [OK] Installed toggle wrapper: ${BIN_DIR}/chitti-2.0-toggle"

check_deps

echo ""
echo "==> Next steps:"
if [ -f "${INSTALL_DIR}/pyproject.toml" ]; then
    echo "    1. Python env: cd ${INSTALL_DIR} && uv sync"
elif [ -f "${INSTALL_DIR}/requirements.txt" ]; then
    echo "    1. Python env: cd ${INSTALL_DIR} && python -m venv .venv && .venv/bin/pip install -r requirements.txt"
fi
echo "    2. Hyprland Lua rules (preview): $(basename "$0") --print-hypr --dir ${INSTALL_DIR}"
echo "       Then reload: hyprctl reload && hyprctl configerrors"
if [ -f "${INSTALL_DIR}/config/com.chitti.os-control.policy" ]; then
    echo "    3. Optional Polkit policy (keeps auth_admin gate):"
    echo "       sudo install -m 644 ${INSTALL_DIR}/config/com.chitti.os-control.policy /usr/share/polkit-1/actions/"
fi
echo "    4. Test HUD demo: $(basename "$0") --demo-hud --dir ${INSTALL_DIR}"
echo "    5. Launch Chitti: chitti-2.0   (ensure ${BIN_DIR} is in your PATH)"
exit 0
__ARCHIVE_BELOW__
STUB_EOF

sed -i "s|__VERSION__|${TAG}|g" "$STUB"
cat "$STUB" "$PAYLOAD" > "$OUT_FILE"
chmod +x "$OUT_FILE"

(
    cd dist
    sha256sum "$OUT_NAME" > "${OUT_NAME}.sha256"
)

echo "Built:"
ls -lh "$OUT_FILE" "$SHA_FILE"
cat "$SHA_FILE"
