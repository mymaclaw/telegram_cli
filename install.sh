#!/usr/bin/env bash
# install.sh — Install the tg-cli tool.
# Idempotent: safe to re-run at any time.
#
# Usage:
#   ./install.sh [--with-hooks]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TG_CLI_DIR="$HOME/.tg-cli"
VENV_DIR="$TG_CLI_DIR/venv"
LOCAL_BIN="$HOME/.local/bin"

WITH_HOOKS=false
for arg in "$@"; do
    case "$arg" in
        --with-hooks) WITH_HOOKS=true ;;
        -h|--help)
            echo "Usage: ./install.sh [--with-hooks]"
            echo ""
            echo "Installs tg-cli into a venv and symlinks to ~/.local/bin."
            echo "After install, use 'tg-cli agents configure' to set up bots."
            echo "See ./setup-agents.sh for a ready-made multi-bot setup."
            exit 0
            ;;
        *) echo "Unknown option: $arg"; exit 1 ;;
    esac
done

# ---------- Dependency checks ----------

check_command() {
    if ! command -v "$1" &>/dev/null; then
        echo "ERROR: '$1' is not installed."
        echo "Install it with:  sudo apt-get install -y $2"
        exit 1
    fi
}

# ---------- Install tg-cli (skip if already available) ----------

if command -v tg-cli &>/dev/null; then
    echo "tg-cli is already installed at $(command -v tg-cli) — skipping install."
elif [ -x "$LOCAL_BIN/tg-cli" ]; then
    echo "tg-cli is already installed at $LOCAL_BIN/tg-cli — skipping install."
else
    echo "Installing tg-cli ..."

    check_command python3 python3
    check_command pip3 python3-pip

    if ! python3 -m venv --help &>/dev/null; then
        echo "ERROR: python3-venv is not installed."
        echo "Install it with:  sudo apt-get install -y python3-venv"
        exit 1
    fi

    echo "All dependencies found."

    if [ ! -d "$VENV_DIR" ]; then
        echo "Creating virtual environment at $VENV_DIR ..."
        mkdir -p "$TG_CLI_DIR"
        python3 -m venv "$VENV_DIR"
    else
        echo "Virtual environment already exists."
    fi

    "$VENV_DIR/bin/pip" install --upgrade pip setuptools >/dev/null
    "$VENV_DIR/bin/pip" install -e "$SCRIPT_DIR" >/dev/null
    echo "tg-cli installed."

    mkdir -p "$LOCAL_BIN"
    SYMLINK_PATH="$LOCAL_BIN/tg-cli"
    [ -L "$SYMLINK_PATH" ] || [ -e "$SYMLINK_PATH" ] && rm -f "$SYMLINK_PATH"
    ln -s "$VENV_DIR/bin/tg-cli" "$SYMLINK_PATH"
    echo "Symlink: $SYMLINK_PATH -> $VENV_DIR/bin/tg-cli"

    # Ensure ~/.local/bin is in PATH permanently
    if ! grep -q '\.local/bin' "$HOME/.bashrc" 2>/dev/null; then
        echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.bashrc"
        echo "Added ~/.local/bin to ~/.bashrc PATH."
    fi
fi

export PATH="$LOCAL_BIN:$PATH"

# ---------- Hooks (optional) ----------

if [ "$WITH_HOOKS" = true ]; then
    HOOKS_SRC="$SCRIPT_DIR/hooks"
    if [ -d "$HOOKS_SRC" ]; then
        echo ""
        echo "Hook scripts available:"
        for hook in "$HOOKS_SRC"/*.sh; do
            echo "  - $(basename "$hook")"
        done
        echo ""
        echo "Add to .claude/settings.json:"
        echo '  "hooks": { "PostToolUse": [{ "matcher": "Stop", "hooks": [{ "type": "command",'
        echo "    \"command\": \"$HOOKS_SRC/notify-complete.sh\" }] }] }"
    else
        echo "No hooks/ directory found."
    fi
fi

# ---------- Done ----------

echo ""
echo "========================================="
echo "  tg-cli installed"
echo "========================================="
echo "  Binary: $(command -v tg-cli)"
echo ""
echo "Next: configure agents with ./setup-agents.sh"
echo "  or manually:"
echo "    tg-cli agents configure --name mybot --bot-token TOKEN --default-chat CHAT --authenticate"
echo "    tg-cli agents listen-tmux --name mybot"
echo ""
