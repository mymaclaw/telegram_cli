#!/bin/bash
# Memory Recall Hook — Fetches recent memories from ChromaDB at session start
# Registered as a SessionStart hook in .claude/settings.json
#
# Outputs recent memories so the agent starts with context from previous sessions.
# Silently exits if ChromaDB is unavailable — never blocks agent startup.

# Read stdin (hook event JSON) but we don't need it for session start
cat > /dev/null 2>&1

# Check if memory-cli is available
command -v memory-cli >/dev/null 2>&1 || exit 0

memories=$(memory-cli recall --query "important context preferences decisions" --limit 5 --format text 2>/dev/null)

# Only output if we got results
if [ -n "$memories" ] && [ "$memories" != "No relevant memories found." ]; then
    echo "Previous session memories from ChromaDB:"
    echo "$memories"
fi

exit 0
