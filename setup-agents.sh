#!/usr/bin/env bash
# setup-agents.sh — Configure all Telegram bot agents and start tmux listeners.
#
# Installs tg-cli if missing, then configures each agent profile
# with its own bot token and starts all listeners in tmux.
#
# Required environment variables (set in .env or export before running):
#   TG_API_ID           — Telegram API ID
#   TG_API_HASH         — Telegram API hash
#   TG_OWNER_ID         — Owner's Telegram user ID
#   TG_DEFAULT_CHAT     — Default chat ID
#   TG_CODER_BOT_TOKEN  — Bot token for the coder agent
#   TG_PLANNER_BOT_TOKEN    — Bot token for the planner agent
#   TG_RESEARCHER_BOT_TOKEN — Bot token for the researcher agent
#
# Usage:
#   ./setup-agents.sh                  # configure + listen all
#   ./setup-agents.sh --configure-only # configure without starting listeners
#   ./setup-agents.sh --listen-only    # start listeners for already-configured agents

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_BIN="$HOME/.local/bin"

# ---------- Load .env if present ----------

if [ -f "$SCRIPT_DIR/.env" ]; then
    set -a
    source "$SCRIPT_DIR/.env"
    set +a
fi

# ---------- Parse arguments ----------

DO_CONFIGURE=true
DO_LISTEN=true

for arg in "$@"; do
    case "$arg" in
        --configure-only) DO_LISTEN=false ;;
        --listen-only)    DO_CONFIGURE=false ;;
        -h|--help)
            cat <<'EOF'
setup-agents.sh — Configure Telegram bot agents and start tmux listeners.

USAGE
  ./setup-agents.sh                   Configure all agents + start listeners
  ./setup-agents.sh --configure-only  Configure agents without starting listeners
  ./setup-agents.sh --listen-only     Start listeners for already-configured agents

REQUIRED ENVIRONMENT VARIABLES
  TG_API_ID, TG_API_HASH, TG_OWNER_ID, TG_DEFAULT_CHAT
  TG_CODER_BOT_TOKEN, TG_PLANNER_BOT_TOKEN, TG_RESEARCHER_BOT_TOKEN

  Set these in a .env file or export them before running.

AGENTS
  coder       General coding assistant bot
  planner     Planning and task management bot
  researcher  Research assistant bot

MANAGING LISTENERS
  tmux ls | grep tg-agent             List running agent sessions
  tmux attach -t tg-agent-coder       Attach to a session
  tmux kill-session -t tg-agent-coder Stop a single agent
  ./setup-agents.sh --listen-only     Restart all listeners
EOF
            exit 0
            ;;
        *) echo "Unknown option: $arg"; exit 1 ;;
    esac
done

# ---------- Ensure tg-cli is installed ----------

export PATH="$LOCAL_BIN:$PATH"

if ! command -v tg-cli &>/dev/null; then
    echo "tg-cli not found — running install.sh ..."
    "$SCRIPT_DIR/install.sh"
    export PATH="$LOCAL_BIN:$PATH"
fi

echo "Using tg-cli at: $(command -v tg-cli)"
echo ""

# ---------- Validate required env vars ----------

if [ "$DO_CONFIGURE" = true ]; then
    MISSING=()
    for var in TG_API_ID TG_API_HASH TG_OWNER_ID TG_DEFAULT_CHAT TG_CODER_BOT_TOKEN TG_PLANNER_BOT_TOKEN TG_RESEARCHER_BOT_TOKEN; do
        if [ -z "${!var:-}" ]; then
            MISSING+=("$var")
        fi
    done
    if [ ${#MISSING[@]} -gt 0 ]; then
        echo "ERROR: Missing required environment variables:"
        for var in "${MISSING[@]}"; do
            echo "  - $var"
        done
        echo ""
        echo "Set them in .env or export before running. See --help for details."
        exit 1
    fi
fi

# ---------- Configure agents ----------

if [ "$DO_CONFIGURE" = true ]; then

    echo "========================================="
    echo "  Configuring agent: coder"
    echo "========================================="
    tg-cli agents configure \
        --name coder \
        --api-id "$TG_API_ID" \
        --api-hash "$TG_API_HASH" \
        --bot-token "$TG_CODER_BOT_TOKEN" \
        --default-chat "$TG_DEFAULT_CHAT" \
        --no-interactive \
        --authenticate
    echo ""

    echo "========================================="
    echo "  Configuring agent: planner"
    echo "========================================="
    tg-cli agents configure \
        --name planner \
        --api-id "$TG_API_ID" \
        --api-hash "$TG_API_HASH" \
        --bot-token "$TG_PLANNER_BOT_TOKEN" \
        --default-chat "$TG_DEFAULT_CHAT" \
        --owner-id "$TG_OWNER_ID" \
        --no-interactive \
        --authenticate
    echo ""

    echo "========================================="
    echo "  Configuring agent: researcher"
    echo "========================================="
    tg-cli agents configure \
        --name researcher \
        --api-id "$TG_API_ID" \
        --api-hash "$TG_API_HASH" \
        --bot-token "$TG_RESEARCHER_BOT_TOKEN" \
        --default-chat "$TG_DEFAULT_CHAT" \
        --owner-id "$TG_OWNER_ID" \
        --no-interactive \
        --authenticate
    echo ""

fi

# ---------- Start tmux listeners ----------

if [ "$DO_LISTEN" = true ]; then
    echo "========================================="
    echo "  Starting tmux listeners"
    echo "========================================="
    tg-cli agents listen-tmux \
        --name coder \
        --name planner \
        --name researcher

    echo ""
    echo "Active sessions:"
    echo "  tg-agent-coder      ->  tmux attach -t tg-agent-coder"
    echo "  tg-agent-planner    ->  tmux attach -t tg-agent-planner"
    echo "  tg-agent-researcher ->  tmux attach -t tg-agent-researcher"
    echo ""
    echo "List all:  tmux ls | grep tg-agent"
fi

echo ""
echo "Done."
