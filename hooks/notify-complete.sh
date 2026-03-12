#!/usr/bin/env bash
# Hook script: Send a Telegram notification when Claude Code completes a task.
# Register this in .claude/settings.json as a post-tool hook.
#
# Usage: hooks/notify-complete.sh [optional message]
#
# Reads default chat from tg-cli config (TG_CLI_CHAT env var or config.toml).
# Runs tg-cli in the background so it never blocks Claude Code.
# Always exits 0 regardless of tg-cli success/failure.

set -euo pipefail

TIMESTAMP="$(date '+%Y-%m-%d %H:%M:%S')"
HOSTNAME="$(hostname)"
WORKDIR="$(pwd)"

CUSTOM_MSG="${1:-Task completed}"

MESSAGE="**Claude Code Notification**
- **Status:** ${CUSTOM_MSG}
- **Time:** ${TIMESTAMP}
- **Host:** ${HOSTNAME}
- **Directory:** \`${WORKDIR}\`"

# Run tg-cli in background; discard output; never fail the hook
(tg-cli send --format markdown -m "${MESSAGE}" >/dev/null 2>&1 &)

exit 0
