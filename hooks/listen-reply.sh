#!/usr/bin/env bash
# Hook script: Send a notification and wait for a Telegram reply.
# The reply text is printed to stdout for Claude Code to consume.
#
# Usage: hooks/listen-reply.sh [optional notification message]
#
# Environment variables:
#   TG_CLI_REPLY_TIMEOUT - Seconds to wait for a reply (default: 300)
#
# Reads default chat from tg-cli config (TG_CLI_CHAT env var or config.toml).
# Always exits 0 regardless of whether a reply is received or tg-cli fails.

set -euo pipefail

TIMEOUT="${TG_CLI_REPLY_TIMEOUT:-300}"
TIMESTAMP="$(date '+%Y-%m-%d %H:%M:%S')"
HOSTNAME="$(hostname)"
WORKDIR="$(pwd)"

CUSTOM_MSG="${1:-Waiting for your reply}"

NOTIFICATION="**Claude Code - Awaiting Reply**
- **Status:** ${CUSTOM_MSG}
- **Time:** ${TIMESTAMP}
- **Host:** ${HOSTNAME}
- **Directory:** \`${WORKDIR}\`
- **Timeout:** ${TIMEOUT}s"

# Send notification (foreground, so it completes before we listen)
tg-cli send --format markdown -m "${NOTIFICATION}" >/dev/null 2>&1 || true

# Listen for a single reply; print the reply text to stdout only when present.
REPLY="$(tg-cli listen --once --timeout "${TIMEOUT}" 2>/dev/null || true)"
if [ -n "${REPLY}" ]; then
    printf "%s\n" "${REPLY}"
fi

exit 0
