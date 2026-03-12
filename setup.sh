#!/usr/bin/env bash
# setup.sh — Interactive setup wizard for tg-cli and Telegram bot agents.
#
# Checks and installs all prerequisites, configures agents interactively,
# symlinks Claude auth, and starts tmux listeners.
#
# Usage:
#   ./setup.sh              # Full interactive wizard
#   ./setup.sh --auto       # Non-interactive (use defaults/existing config)
#   ./setup.sh --status     # Show status of all agents
#   ./setup.sh --uninstall  # Remove tg-cli, agents, and all data
#   ./setup.sh --help       # Show help

set -euo pipefail

# ─── Colors & Formatting ─────────────────────────────────────────────────────

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
BOLD='\033[1m'
DIM='\033[2m'
NC='\033[0m' # No Color

print_header() {
    echo ""
    echo -e "${BOLD}${BLUE}╔══════════════════════════════════════════════════╗${NC}"
    echo -e "${BOLD}${BLUE}║${NC}  ${BOLD}$1${NC}"
    echo -e "${BOLD}${BLUE}╚══════════════════════════════════════════════════╝${NC}"
    echo ""
}

print_step() {
    echo -e "  ${CYAN}▸${NC} $1"
}

print_ok() {
    echo -e "  ${GREEN}✓${NC} $1"
}

print_warn() {
    echo -e "  ${YELLOW}!${NC} $1"
}

print_err() {
    echo -e "  ${RED}✗${NC} $1"
}

print_info() {
    echo -e "  ${DIM}$1${NC}"
}

prompt_value() {
    local prompt="$1"
    local default="$2"
    local result
    if [ -n "$default" ]; then
        echo -en "  ${CYAN}?${NC} ${prompt} ${DIM}[${default}]${NC}: " >&2
        read -r result
        echo "${result:-$default}"
    else
        echo -en "  ${CYAN}?${NC} ${prompt}: " >&2
        read -r result
        echo "$result"
    fi
}

prompt_secret() {
    local prompt="$1"
    local default="$2"
    local result
    if [ -n "$default" ]; then
        local masked="${default:0:8}...${default: -4}"
        echo -en "  ${CYAN}?${NC} ${prompt} ${DIM}[${masked}]${NC}: " >&2
        read -r result
        echo "${result:-$default}"
    else
        echo -en "  ${CYAN}?${NC} ${prompt}: " >&2
        read -r result
        echo "$result"
    fi
}

prompt_yn() {
    local prompt="$1"
    local default="${2:-y}"
    local yn_hint
    if [ "$default" = "y" ]; then yn_hint="Y/n"; else yn_hint="y/N"; fi
    echo -en "  ${CYAN}?${NC} ${prompt} ${DIM}[${yn_hint}]${NC}: "
    read -r answer
    answer="${answer:-$default}"
    [[ "$answer" =~ ^[Yy] ]]
}

# ─── Constants ────────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TG_CLI_DIR="$HOME/.tg-cli"
VENV_DIR="$TG_CLI_DIR/venv"
LOCAL_BIN="$HOME/.local/bin"
AGENTS_BASE="$HOME/.tg-agents"

AUTO_MODE=false
STATUS_MODE=false
UNINSTALL_MODE=false

# ─── Parse Arguments ─────────────────────────────────────────────────────────

for arg in "$@"; do
    case "$arg" in
        --auto) AUTO_MODE=true ;;
        --status) STATUS_MODE=true ;;
        --uninstall) UNINSTALL_MODE=true ;;
        -h|--help)
            cat <<'EOF'
setup.sh — Interactive setup wizard for tg-cli

USAGE
  ./setup.sh              Full interactive wizard
  ./setup.sh --auto       Non-interactive with defaults
  ./setup.sh --status     Show status of all agents
  ./setup.sh --uninstall  Remove tg-cli, agents, and all data
  ./setup.sh --help       Show this help

WHAT IT DOES
  1. Checks & installs prerequisites (python3, tmux, claude)
  2. Installs tg-cli into a virtual environment
  3. Walks you through configuring each agent (tokens, chat IDs)
  4. Symlinks Claude auth for each agent
  5. Starts tmux listeners

PREREQUISITES (auto-installed if missing)
  - python3, pip3, python3-venv
  - tmux
  - claude (Claude Code CLI)
EOF
            exit 0
            ;;
        *) echo "Unknown option: $arg"; exit 1 ;;
    esac
done

# ─── Detect OS & Package Manager ─────────────────────────────────────────────

detect_platform() {
    OS="$(uname -s)"
    ARCH="$(uname -m)"

    case "$OS" in
        Darwin) PLATFORM="macos" ;;
        Linux)  PLATFORM="linux" ;;
        *)      PLATFORM="unknown" ;;
    esac

    # Detect package manager
    PKG_MANAGER=""
    PKG_INSTALL=""
    if command -v brew &>/dev/null; then
        PKG_MANAGER="brew"
        PKG_INSTALL="brew install"
    elif command -v apt-get &>/dev/null; then
        PKG_MANAGER="apt"
        PKG_INSTALL="sudo apt-get install -y"
    elif command -v dnf &>/dev/null; then
        PKG_MANAGER="dnf"
        PKG_INSTALL="sudo dnf install -y"
    elif command -v yum &>/dev/null; then
        PKG_MANAGER="yum"
        PKG_INSTALL="sudo yum install -y"
    elif command -v pacman &>/dev/null; then
        PKG_MANAGER="pacman"
        PKG_INSTALL="sudo pacman -S --noconfirm"
    elif command -v apk &>/dev/null; then
        PKG_MANAGER="apk"
        PKG_INSTALL="sudo apk add"
    fi
}

# ─── Status Mode ──────────────────────────────────────────────────────────────

show_status() {
    print_header "tg-cli Agent Status"

    # Check tg-cli
    if command -v tg-cli &>/dev/null; then
        print_ok "tg-cli installed at $(command -v tg-cli)"
    else
        print_err "tg-cli not installed"
    fi

    # Check agents
    if [ -d "$AGENTS_BASE" ]; then
        for agent_dir in "$AGENTS_BASE"/*/; do
            [ -d "$agent_dir" ] || continue
            local name
            name="$(basename "$agent_dir")"
            local config="$agent_dir/.tg-cli/config.toml"
            local session="tg-agent-$name"

            echo ""
            echo -e "  ${BOLD}Agent: $name${NC}"

            if [ -f "$config" ]; then
                print_ok "Config: $config"
                local token
                token=$(grep '^bot_token' "$config" 2>/dev/null | cut -d'"' -f2 || echo "")
                if [ -n "$token" ] && [ "$token" != "REPLACE_WITH_RESEARCHER_BOT_TOKEN" ]; then
                    local masked="${token:0:8}...${token: -4}"
                    print_info "Bot token: $masked"
                else
                    print_warn "Bot token: not configured"
                fi
            else
                print_err "Config: missing"
            fi

            if [ -L "$agent_dir/.claude" ]; then
                print_ok "Claude symlink: OK"
            else
                print_warn "Claude symlink: missing"
            fi

            if tmux has-session -t "$session" 2>/dev/null; then
                print_ok "Listener: running (tmux attach -t $session)"
            else
                print_warn "Listener: not running"
            fi
        done
    else
        print_info "No agents configured yet."
    fi
    echo ""
}

if [ "$STATUS_MODE" = true ]; then
    detect_platform
    show_status
    exit 0
fi

# ─── Uninstall Mode ──────────────────────────────────────────────────────────

do_uninstall() {
    print_header "tg-cli Uninstall"

    # Discover installed agents
    local installed_agents=()
    if [ -d "$AGENTS_BASE" ]; then
        for agent_dir in "$AGENTS_BASE"/*/; do
            [ -d "$agent_dir" ] || continue
            installed_agents+=("$(basename "$agent_dir")")
        done
    fi

    if [ ${#installed_agents[@]} -eq 0 ] && [ ! -d "$TG_CLI_DIR" ] && ! command -v tg-cli &>/dev/null; then
        print_info "Nothing to uninstall."
        exit 0
    fi

    # Choose scope
    echo -e "  ${BOLD}What would you like to remove?${NC}"
    echo ""
    echo -e "    ${CYAN}1)${NC} Everything — tg-cli, all agents, venv, configs"
    echo -e "    ${CYAN}2)${NC} Select agents to remove (keep tg-cli installed)"
    echo -e "    ${CYAN}3)${NC} Cancel"
    echo ""
    echo -en "  ${CYAN}?${NC} Choose [1/2/3]: "
    read -r choice

    case "$choice" in
        1) uninstall_all "${installed_agents[@]}" ;;
        2) uninstall_select "${installed_agents[@]}" ;;
        *) echo ""; print_info "Cancelled."; exit 0 ;;
    esac
}

uninstall_agent() {
    local name="$1"
    local session="tg-agent-$name"
    local agent_home="$AGENTS_BASE/$name"

    # Stop tmux listener
    if tmux has-session -t "$session" 2>/dev/null; then
        tmux kill-session -t "$session"
        print_ok "Stopped listener: $session"
    fi

    # Remove agent directory
    if [ -d "$agent_home" ]; then
        rm -rf "$agent_home"
        print_ok "Removed: $agent_home"
    fi
}

uninstall_select() {
    local agents=("$@")

    if [ ${#agents[@]} -eq 0 ]; then
        print_info "No agents installed."
        return
    fi

    echo ""
    echo -e "  ${BOLD}Installed agents:${NC}"
    local agents_to_remove=()

    for agent in "${agents[@]}"; do
        if prompt_yn "Remove agent '$agent'?" "n"; then
            agents_to_remove+=("$agent")
        fi
    done

    if [ ${#agents_to_remove[@]} -eq 0 ]; then
        print_info "No agents selected."
        return
    fi

    echo ""
    print_warn "This will permanently delete the following agents:"
    for agent in "${agents_to_remove[@]}"; do
        echo -e "    ${RED}•${NC} $agent  ($AGENTS_BASE/$agent/)"
    done
    echo ""

    if prompt_yn "Proceed with removal?" "n"; then
        for agent in "${agents_to_remove[@]}"; do
            uninstall_agent "$agent"
        done
        echo ""
        print_ok "Selected agents removed."

        # Clean up agents base dir if empty
        if [ -d "$AGENTS_BASE" ] && [ -z "$(ls -A "$AGENTS_BASE" 2>/dev/null)" ]; then
            rmdir "$AGENTS_BASE"
            print_ok "Removed empty $AGENTS_BASE"
        fi
    else
        print_info "Cancelled."
    fi
}

uninstall_all() {
    local agents=("$@")

    echo ""
    print_warn "This will permanently remove:"
    echo -e "    ${RED}•${NC} All agent configs and data  ($AGENTS_BASE/)"
    echo -e "    ${RED}•${NC} tg-cli virtual environment  ($VENV_DIR/)"
    echo -e "    ${RED}•${NC} tg-cli config directory     ($TG_CLI_DIR/)"
    echo -e "    ${RED}•${NC} tg-cli binary symlink       ($LOCAL_BIN/tg-cli)"
    echo -e "    ${RED}•${NC} All running agent listeners"
    echo ""
    print_info "This will NOT remove:"
    echo -e "    ${DIM}•${NC} This source repo ($SCRIPT_DIR)"
    echo -e "    ${DIM}•${NC} Claude CLI or Claude auth"
    echo -e "    ${DIM}•${NC} tmux, python3, or other system packages"
    echo ""

    if ! prompt_yn "Are you sure you want to uninstall everything?" "n"; then
        print_info "Cancelled."
        exit 0
    fi

    echo ""

    # 1. Stop all agent listeners
    for agent in "${agents[@]}"; do
        local session="tg-agent-$agent"
        if tmux has-session -t "$session" 2>/dev/null; then
            tmux kill-session -t "$session"
            print_ok "Stopped listener: $session"
        fi
    done

    # 2. Remove all agent directories
    if [ -d "$AGENTS_BASE" ]; then
        rm -rf "$AGENTS_BASE"
        print_ok "Removed: $AGENTS_BASE"
    fi

    # 3. Remove tg-cli symlink
    if [ -L "$LOCAL_BIN/tg-cli" ] || [ -e "$LOCAL_BIN/tg-cli" ]; then
        rm -f "$LOCAL_BIN/tg-cli"
        print_ok "Removed: $LOCAL_BIN/tg-cli"
    fi

    # 4. Remove venv and config dir
    if [ -d "$TG_CLI_DIR" ]; then
        rm -rf "$TG_CLI_DIR"
        print_ok "Removed: $TG_CLI_DIR"
    fi

    echo ""
    echo -e "${BOLD}${GREEN}  Uninstall complete.${NC}"
    echo -e "  ${DIM}To reinstall, run: ./setup.sh${NC}"
    echo ""
}

if [ "$UNINSTALL_MODE" = true ]; then
    detect_platform
    do_uninstall
    exit 0
fi

# ─── Welcome ──────────────────────────────────────────────────────────────────

echo ""
echo -e "${BOLD}${BLUE}  ╔════════════════════════════════════════════════════════╗${NC}"
echo -e "${BOLD}${BLUE}  ║                                                        ║${NC}"
echo -e "${BOLD}${BLUE}  ║${NC}   ${BOLD}tg-cli Setup Wizard${NC}                                 ${BOLD}${BLUE}║${NC}"
echo -e "${BOLD}${BLUE}  ║${NC}   ${DIM}Telegram bot agents powered by Claude${NC}                ${BOLD}${BLUE}║${NC}"
echo -e "${BOLD}${BLUE}  ║                                                        ║${NC}"
echo -e "${BOLD}${BLUE}  ╚════════════════════════════════════════════════════════╝${NC}"
echo ""

detect_platform
print_info "Platform: $PLATFORM ($ARCH) | Package manager: ${PKG_MANAGER:-none detected}"
echo ""

# ─── Step 1: Prerequisites ───────────────────────────────────────────────────

print_header "Step 1/4 — Prerequisites"

install_package() {
    local pkg="$1"
    local brew_pkg="${2:-$1}"
    local apt_pkg="${3:-$1}"

    if [ -n "$PKG_INSTALL" ]; then
        case "$PKG_MANAGER" in
            brew)   echo ""; $PKG_INSTALL "$brew_pkg" ;;
            apt)    $PKG_INSTALL "$apt_pkg" ;;
            dnf)    $PKG_INSTALL "$apt_pkg" ;;
            yum)    $PKG_INSTALL "$apt_pkg" ;;
            pacman) $PKG_INSTALL "$apt_pkg" ;;
            apk)    $PKG_INSTALL "$apt_pkg" ;;
        esac
    else
        print_err "No package manager found. Please install $pkg manually."
        exit 1
    fi
}

# Python 3
if command -v python3 &>/dev/null; then
    PYTHON_VERSION=$(python3 --version 2>&1 | awk '{print $2}')
    print_ok "Python 3 ($PYTHON_VERSION)"
else
    print_warn "Python 3 not found — installing..."
    install_package python3 python3 python3
    print_ok "Python 3 installed"
fi

# pip3
if command -v pip3 &>/dev/null || python3 -m pip --version &>/dev/null 2>&1; then
    print_ok "pip3"
else
    print_warn "pip3 not found — installing..."
    install_package pip3 python3 python3-pip
    print_ok "pip3 installed"
fi

# python3-venv
if python3 -m venv --help &>/dev/null 2>&1; then
    print_ok "python3-venv"
else
    print_warn "python3-venv not found — installing..."
    # On macOS with brew, venv is included with python3
    if [ "$PLATFORM" = "macos" ]; then
        print_info "On macOS, venv is included with Python 3 from Homebrew"
        install_package python3 python3 python3
    else
        install_package python3-venv python3 python3-venv
    fi
    print_ok "python3-venv installed"
fi

# tmux
if command -v tmux &>/dev/null; then
    TMUX_VERSION=$(tmux -V 2>&1 | awk '{print $2}')
    print_ok "tmux ($TMUX_VERSION)"
else
    print_warn "tmux not found — installing..."
    install_package tmux tmux tmux
    print_ok "tmux installed"
fi

# Claude Code CLI
if command -v claude &>/dev/null; then
    print_ok "Claude Code CLI"

    # Check if logged in
    if [ -f "$HOME/.claude.json" ]; then
        if grep -q "oauthAccount" "$HOME/.claude.json" 2>/dev/null; then
            print_ok "Claude auth: logged in"
        else
            print_warn "Claude auth: not logged in"
            print_info "Run 'claude /login' to authenticate"
            if [ "$AUTO_MODE" = false ]; then
                if prompt_yn "Open Claude login now?"; then
                    claude /login || true
                fi
            fi
        fi
    else
        print_warn "Claude auth: no config found"
        print_info "Run 'claude /login' after setup"
    fi
else
    print_warn "Claude Code CLI not found"
    if [ "$PLATFORM" = "macos" ]; then
        print_info "Install with: brew install claude"
    else
        print_info "Install with: npm install -g @anthropic-ai/claude-code"
    fi

    if [ "$AUTO_MODE" = false ]; then
        if prompt_yn "Attempt to install Claude Code CLI now?"; then
            if [ "$PLATFORM" = "macos" ] && command -v brew &>/dev/null; then
                brew install claude
            elif command -v npm &>/dev/null; then
                npm install -g @anthropic-ai/claude-code
            else
                print_err "Cannot auto-install Claude CLI. Please install manually."
                print_info "See: https://docs.anthropic.com/en/docs/claude-code"
            fi
        fi
    fi
fi

echo ""
print_ok "All prerequisites checked"

# ─── Step 2: Install tg-cli ──────────────────────────────────────────────────

print_header "Step 2/4 — Install tg-cli"

export PATH="$LOCAL_BIN:$PATH"

if command -v tg-cli &>/dev/null; then
    print_ok "tg-cli already installed at $(command -v tg-cli)"
else
    print_step "Creating virtual environment..."
    mkdir -p "$TG_CLI_DIR"
    python3 -m venv "$VENV_DIR"
    print_ok "Virtual environment: $VENV_DIR"

    print_step "Installing tg-cli..."
    "$VENV_DIR/bin/pip" install --upgrade pip setuptools >/dev/null 2>&1
    "$VENV_DIR/bin/pip" install -e "$SCRIPT_DIR" >/dev/null 2>&1
    print_ok "tg-cli package installed"

    print_step "Creating symlink..."
    mkdir -p "$LOCAL_BIN"
    SYMLINK_PATH="$LOCAL_BIN/tg-cli"
    [ -L "$SYMLINK_PATH" ] || [ -e "$SYMLINK_PATH" ] && rm -f "$SYMLINK_PATH"
    ln -s "$VENV_DIR/bin/tg-cli" "$SYMLINK_PATH"
    print_ok "Symlink: $SYMLINK_PATH"

    # Add to PATH in shell profiles
    for rcfile in "$HOME/.bashrc" "$HOME/.zshrc"; do
        if [ -f "$rcfile" ] && ! grep -q '\.local/bin' "$rcfile" 2>/dev/null; then
            echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$rcfile"
            print_ok "Added ~/.local/bin to $(basename "$rcfile") PATH"
        fi
    done

    export PATH="$LOCAL_BIN:$PATH"
    print_ok "tg-cli installed successfully"
fi

# ─── Step 3: Configure Agents ────────────────────────────────────────────────

print_header "Step 3/4 — Configure Agents"

# ── Helpers ──

load_shared_from_existing() {
    # Try to find shared values from any existing agent config
    SHARED_API_ID=""
    SHARED_API_HASH=""
    SHARED_DEFAULT_CHAT=""
    SHARED_OWNER_ID=""

    for conf in "$AGENTS_BASE"/*/".tg-cli/config.toml"; do
        [ -f "$conf" ] || continue
        [ -z "$SHARED_API_ID" ]      && SHARED_API_ID=$(grep '^api_id' "$conf" 2>/dev/null | cut -d'"' -f2 || true)
        [ -z "$SHARED_API_HASH" ]    && SHARED_API_HASH=$(grep '^api_hash' "$conf" 2>/dev/null | cut -d'"' -f2 || true)
        [ -z "$SHARED_DEFAULT_CHAT" ] && SHARED_DEFAULT_CHAT=$(grep '^default_chat' "$conf" 2>/dev/null | cut -d'"' -f2 || true)
        [ -z "$SHARED_OWNER_ID" ]    && SHARED_OWNER_ID=$(grep '^allowed_sender_ids' "$conf" 2>/dev/null | cut -d'"' -f2 || true)
        break
    done
}

is_agent_configured() {
    local name="$1"
    local config="$AGENTS_BASE/$name/.tg-cli/config.toml"
    if [ -f "$config" ]; then
        local token
        token=$(grep '^bot_token' "$config" 2>/dev/null | cut -d'"' -f2 || echo "")
        # Configured = has a non-empty, non-placeholder token
        [ -n "$token" ] && [ "$token" != "REPLACE_WITH_BOT_TOKEN" ]
    else
        return 1
    fi
}

prompt_agent_name() {
    local result
    while true; do
        result=$(prompt_value "Agent name (lowercase, e.g. coder, planner)" "")
        if [ -z "$result" ]; then
            echo ""
            return 1
        elif [[ "$result" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
            echo "$result"
            return 0
        else
            print_err "Invalid name. Use lowercase letters, numbers, hyphens, or underscores."
        fi
    done
}

configure_agent() {
    local name="$1"
    local bot_token="$2"

    print_step "Configuring $name..."
    tg-cli agents configure \
        --name "$name" \
        --api-id "$SHARED_API_ID" \
        --api-hash "$SHARED_API_HASH" \
        --bot-token "$bot_token" \
        --default-chat "$SHARED_DEFAULT_CHAT" \
        --owner-id "$SHARED_OWNER_ID" \
        --no-interactive 2>&1 | while read -r line; do print_info "$line"; done

    # Symlink Claude auth
    local agent_home="$AGENTS_BASE/$name"
    if [ -d "$HOME/.claude" ] && [ ! -L "$agent_home/.claude" ]; then
        ln -sf "$HOME/.claude" "$agent_home/.claude"
    fi
    if [ -f "$HOME/.claude.json" ] && [ ! -L "$agent_home/.claude.json" ]; then
        rm -f "$agent_home/.claude.json"
        ln -sf "$HOME/.claude.json" "$agent_home/.claude.json"
    fi

    print_ok "$name configured"
    return 0
}

# ── Load existing values ──

load_shared_from_existing

# ── Auto mode: reconfigure existing agents ──

if [ "$AUTO_MODE" = true ]; then
    if [ -z "$SHARED_API_ID" ] || [ -z "$SHARED_API_HASH" ]; then
        print_err "No existing config found. Run without --auto for interactive setup."
        exit 1
    fi

    CONFIGURED_AGENTS=()
    for agent_dir in "$AGENTS_BASE"/*/; do
        [ -d "$agent_dir" ] || continue
        agent_name="$(basename "$agent_dir")"
        config="$agent_dir/.tg-cli/config.toml"
        bot_token=$(grep '^bot_token' "$config" 2>/dev/null | cut -d'"' -f2 || echo "")
        if [ -n "$bot_token" ]; then
            configure_agent "$agent_name" "$bot_token"
            CONFIGURED_AGENTS+=("$agent_name")
        else
            print_warn "No bot token for $agent_name — skipping"
        fi
    done

    if [ ${#CONFIGURED_AGENTS[@]} -eq 0 ]; then
        print_warn "No agents configured."
        echo ""
        exit 0
    fi
else

# ── Interactive mode: step-by-step ──

# Step 3a: Telegram API ID
echo -e "  ${BOLD}Step 1 — Telegram API ID${NC}"
echo -e "  ${DIM}This is shared across all your agents (you only need one).${NC}"
echo ""
echo -e "  ${DIM}How to get it:${NC}"
echo -e "  ${DIM}  1. Go to ${CYAN}https://my.telegram.org${NC}"
echo -e "  ${DIM}  2. Log in with your phone number${NC}"
echo -e "  ${DIM}  3. Click ${CYAN}API development tools${NC}"
echo -e "  ${DIM}  4. Create an app (any name) — your API ID is the number shown${NC}"
echo ""

if [ -n "$SHARED_API_ID" ]; then
    print_ok "Already configured: API ID = $SHARED_API_ID"
    if prompt_yn "Update?" "n"; then
        SHARED_API_ID=$(prompt_value "Telegram API ID" "$SHARED_API_ID")
    fi
else
    SHARED_API_ID=$(prompt_value "Telegram API ID" "")
fi
echo ""

if [ -z "$SHARED_API_ID" ]; then
    print_err "API ID is required."
    exit 1
fi

# Step 3b: Telegram API Hash
echo -e "  ${BOLD}Step 2 — Telegram API Hash${NC}"
echo -e "  ${DIM}Found on the same page as your API ID at ${CYAN}https://my.telegram.org${NC}"
echo ""

if [ -n "$SHARED_API_HASH" ]; then
    local_masked_hash="${SHARED_API_HASH:0:8}...${SHARED_API_HASH: -4}"
    print_ok "Already configured: API Hash = $local_masked_hash"
    if prompt_yn "Update?" "n"; then
        SHARED_API_HASH=$(prompt_secret "Telegram API Hash" "$SHARED_API_HASH")
    fi
else
    SHARED_API_HASH=$(prompt_secret "Telegram API Hash" "")
fi
echo ""

if [ -z "$SHARED_API_HASH" ]; then
    print_err "API Hash is required."
    exit 1
fi

# Step 3c: Your Telegram user ID
echo -e "  ${BOLD}Step 3 — Your Telegram user ID${NC}"
echo -e "  ${DIM}This is used as the default chat and to restrict who can talk to your bots.${NC}"
echo ""
echo -e "  ${DIM}How to get it:${NC}"
echo -e "  ${DIM}  1. Open Telegram and search for ${CYAN}@userinfobot${NC}"
echo -e "  ${DIM}  2. Send ${CYAN}/start${NC}${DIM} — it will reply with your user ID${NC}"
echo ""

if [ -n "$SHARED_DEFAULT_CHAT" ]; then
    print_ok "Already configured: User ID = $SHARED_DEFAULT_CHAT"
    if ! prompt_yn "Update this value?" "n"; then
        SHARED_OWNER_ID="${SHARED_OWNER_ID:-$SHARED_DEFAULT_CHAT}"
        echo ""
    else
        SHARED_DEFAULT_CHAT=$(prompt_value "Your Telegram user ID" "$SHARED_DEFAULT_CHAT")
        SHARED_OWNER_ID=$(prompt_value "Owner ID (usually same as above)" "${SHARED_OWNER_ID:-$SHARED_DEFAULT_CHAT}")
        echo ""
    fi
else
    SHARED_DEFAULT_CHAT=$(prompt_value "Your Telegram user ID" "")
    SHARED_OWNER_ID=$(prompt_value "Owner ID (usually same as above)" "${SHARED_OWNER_ID:-$SHARED_DEFAULT_CHAT}")
    echo ""
fi

# Step 3d: Configure agents one by one
echo -e "  ${BOLD}Step 4 — Configure agents${NC}"
echo -e "  ${DIM}Each agent needs its own Telegram bot and token.${NC}"
echo ""
echo -e "  ${DIM}How to get a bot token:${NC}"
echo -e "  ${DIM}  1. Open Telegram and search for ${CYAN}@BotFather${NC}"
echo -e "  ${DIM}  2. Send ${CYAN}/newbot${NC}${DIM} and follow the prompts to create a bot${NC}"
echo -e "  ${DIM}  3. Copy the token it gives you (e.g. ${CYAN}123456:ABC-DEF1234ghIkl...${NC}${DIM})${NC}"
echo -e "  ${DIM}  Repeat for each agent — every agent needs a separate bot.${NC}"
echo ""

# Review already-configured agents one by one
CONFIGURED_AGENTS=()
if [ -d "$AGENTS_BASE" ]; then
    for agent_dir in "$AGENTS_BASE"/*/; do
        [ -d "$agent_dir" ] || continue
        existing_name="$(basename "$agent_dir")"
        if is_agent_configured "$existing_name"; then
            existing_config="$agent_dir/.tg-cli/config.toml"
            existing_token=$(grep '^bot_token' "$existing_config" 2>/dev/null | cut -d'"' -f2 || echo "")
            masked_token="${existing_token:0:8}...${existing_token: -4}"
            print_ok "Agent '${existing_name}' is already configured (token: $masked_token)"
            if prompt_yn "Reconfigure '$existing_name'?" "n"; then
                bot_token=$(prompt_secret "New bot token for $existing_name" "$existing_token")
                if [ -n "$bot_token" ]; then
                    configure_agent "$existing_name" "$bot_token"
                fi
            fi
            CONFIGURED_AGENTS+=("$existing_name")
            echo ""
        fi
    done
fi

# Add new agents interactively
while true; do
    if [ ${#CONFIGURED_AGENTS[@]} -eq 0 ]; then
        # Must configure at least one agent
        echo -e "  ${DIM}Pick a name for your agent (e.g. coder, planner, researcher).${NC}"
        echo -e "  ${DIM}Use lowercase letters, numbers, hyphens, or underscores.${NC}"
        agent_name=$(prompt_value "Agent name" "")
        if [ -z "$agent_name" ]; then
            print_warn "You need at least one agent. Please enter a name."
            continue
        fi
    else
        if ! prompt_yn "Add another agent?" "n"; then
            break
        fi
        agent_name=$(prompt_value "Agent name" "")
        if [ -z "$agent_name" ]; then
            continue
        fi
    fi

    # Validate name
    if ! [[ "$agent_name" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
        print_err "Invalid name. Use lowercase letters, numbers, hyphens, or underscores (e.g. coder, my-bot)."
        continue
    fi

    # Check if this name already exists
    if is_agent_configured "$agent_name"; then
        print_ok "Agent '$agent_name' is already configured."
        continue
    fi

    echo -e "  ${DIM}Open ${CYAN}@BotFather${NC}${DIM} on Telegram → ${CYAN}/newbot${NC}${DIM} to create a bot for this agent.${NC}"
    bot_token=$(prompt_secret "Bot token for $agent_name" "")

    if [ -z "$bot_token" ]; then
        print_warn "No bot token provided — skipping $agent_name"
        continue
    fi

    configure_agent "$agent_name" "$bot_token"
    CONFIGURED_AGENTS+=("$agent_name")
    echo ""
done

if [ ${#CONFIGURED_AGENTS[@]} -eq 0 ]; then
    print_warn "No agents configured."
    echo ""
    exit 0
fi

fi  # end interactive mode

# ─── Step 4: Start Listeners ─────────────────────────────────────────────────

print_header "Step 4/4 — Start Listeners"

START_LISTENERS=true
if [ "$AUTO_MODE" = false ]; then
    if ! prompt_yn "Start tmux listeners for configured agents?" "y"; then
        START_LISTENERS=false
    fi
fi

if [ "$START_LISTENERS" = true ]; then
    LISTEN_ARGS=()
    for agent in "${CONFIGURED_AGENTS[@]}"; do
        LISTEN_ARGS+=(--name "$agent")
    done

    tg-cli agents listen-tmux "${LISTEN_ARGS[@]}" 2>&1 | while read -r line; do
        print_ok "$line"
    done

    echo ""
    echo -e "  ${BOLD}Running agents:${NC}"
    for agent in "${CONFIGURED_AGENTS[@]}"; do
        local_session="tg-agent-$agent"
        if tmux has-session -t "$local_session" 2>/dev/null; then
            print_ok "$agent  →  tmux attach -t $local_session"
        else
            print_warn "$agent  →  failed to start"
        fi
    done
else
    print_info "Skipped. Start later with:"
    print_info "  tg-cli agents listen-tmux --name coder --name planner"
fi

# ─── Done ─────────────────────────────────────────────────────────────────────

echo ""
echo -e "${BOLD}${GREEN}  ╔════════════════════════════════════════════════════════╗${NC}"
echo -e "${BOLD}${GREEN}  ║${NC}   ${BOLD}${GREEN}Setup complete!${NC}                                      ${BOLD}${GREEN}║${NC}"
echo -e "${BOLD}${GREEN}  ╚════════════════════════════════════════════════════════╝${NC}"
echo ""
echo -e "  ${BOLD}Useful commands:${NC}"
echo -e "    ${CYAN}./setup.sh --status${NC}               Check agent status"
echo -e "    ${CYAN}tmux attach -t tg-agent-coder${NC}     Attach to agent session"
echo -e "    ${CYAN}tmux ls | grep tg-agent${NC}           List running agents"
echo -e "    ${CYAN}tg-cli agents configure${NC}           Configure a new agent"
echo ""
