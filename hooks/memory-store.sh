#!/bin/bash
# Memory Store Hook — Saves a memory to ChromaDB
# Utility script for agents and hooks to persist information across sessions.
#
# Usage: ./memory-store.sh --text "memory text" [--agent name] [--tags "tag1,tag2"] [--priority normal|important|critical]

# Check if memory-cli is available
command -v memory-cli >/dev/null 2>&1 || exit 0

memory-cli store "$@" 2>/dev/null

exit 0
