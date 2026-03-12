# Ralph Agent Instructions

## Overview

Ralph is an autonomous AI agent loop that runs AI coding tools (Codex or Claude) repeatedly until all PRD items are complete. Each iteration is a fresh instance with clean context.

## Commands

```bash

# Run Ralph with Amp (default)
./scripts/ralph/ralph.sh [max_iterations]

# Run Ralph with Claude Code
./scripts/ralph/ralph.sh  [max_iterations]
```

## Key Files

- `ralph.sh` - The bash loop that spawns fresh AI instances 
- `prompt.md` - Instructions given to each codex instance
-  `AGENTS.md` - Instructions given to each Codex instance
- `prd.json.example` - Example PRD format




## Patterns

- Each iteration spawns a fresh AI instance (Codex) with clean context
- Memory persists via git history, `progress.txt`, and `prd.json`
- Stories should be small enough to complete in one context window
- Always update AGENTS.md with discovered patterns for future iterations
- In `src/tg_cli/cli.py`, call `click.Parameter.make_metavar(ctx)` with an explicit `click.Context` when serializing arguments; newer Click typing expects the context parameter.
- For streaming text-path tests in `tests/test_listen.py`, return a placeholder message with a stable `.id` from `client.send_message` and assert every `client.edit_message` call reuses that id while edited text grows monotonically.
- For supported image-attachment streaming tests in `tests/test_listen.py`, patch `_run_codex_command_stream` (not only `_run_codex_command`) and assert chunk/completion edits reuse the single placeholder id while downloaded attachments are cleaned up.
- For stream-edit retry tests in `tests/test_listen.py`, use generic rate-limit errors when validating configured exponential backoff because `FLOOD_WAIT_*` payloads intentionally override backoff with server-provided wait seconds.
- For stream telemetry in `listen.py`, emit reliability counters via `_emit_stream_reliability_event(...)` and normalize failure categories with `_normalize_stream_failure_category(...)` so `stream_success`, `stream_retry`, `stream_fallback`, and `stream_failure` stay consistent.
- When patching `time.perf_counter` in streaming tests, provide enough values for request start, stream-start timing, first-chunk latency measurement, and final elapsed logging.
- The `stream_first_chunk_latency` telemetry event should always include `channel`, `source_message_id`, `stream_reply_id`, and `latency_seconds` so first-visible-update timing stays correlatable.
- For first-update SLO coverage in `listen.py`, pass request start time into `_stream_codex_response_with_edits(...)` and emit `stream_first_visible_update_latency` on the first successful placeholder edit (with a `stream_first_visible_update_delayed` log when latency exceeds target).
