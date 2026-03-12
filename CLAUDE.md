# Project: AGENT Telegram Message CLI

## Memory System — ChromaDB via memory-cli

**DO NOT use the built-in markdown file memory system.** All agent memory uses ChromaDB via the `memory-cli` command (installed at `/usr/local/bin/memory-cli`).

### How to Use

**Recall memories** (do this at the start of each conversation for context):
```bash
memory-cli recall --query "<relevant topic>" --format json
```

**Store memories** (save important learnings, preferences, decisions):
```bash
memory-cli store --text "<what to remember>" --agent <agent-name> --tags "<tags>" --priority <normal|important|critical>
```

**Search memories** (detailed search with metadata):
```bash
memory-cli search --query "<search term>"
```

**List recent memories**:
```bash
memory-cli list --limit 10
```

### When to Store Memories
- User preferences and workflow choices
- Architectural decisions made during conversations
- Key debugging insights and solutions
- Project patterns confirmed across interactions
- Anything the user explicitly asks to remember

### When NOT to Store
- Temporary task-specific context
- Information already in CLAUDE.md or code comments
- Unverified or speculative conclusions
