"""Listen for incoming messages in a Telegram chat."""

import asyncio
import hashlib
import json
import mimetypes
import os
import re
import tempfile
import subprocess
import time
import signal
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    AsyncIterable,
    Callable,
    Iterable,
    Iterator,
    Optional,
    TypedDict,
    cast,
)

import click
from telethon import TelegramClient, events  # type: ignore[import-untyped]

from tg_cli.client import AuthenticationError, get_client
import tg_cli.config as config_module
from tg_cli.config import ensure_missing_required_config, resolve_config_value
from tg_cli.model_client import (
    ModelStreamEvent,
    ModelStreamError,
    NonStreamingModelAdapter,
)

PROGRESS_THRESHOLD = 1 * 1024 * 1024  # 1 MB
CLAUDE_COMMAND = ("claude", "-p")
CLAUDE_DANGEROUS_MODE_FLAG = "--dangerously-skip-permissions"
CLAUDE_TIMEOUT_SECONDS = 1200
CLAUDE_STREAM_PLACEHOLDER = "Processing your message..."
CONVERSATION_TURN_WINDOW_DEFAULT = 10
STREAM_EDIT_MIN_INTERVAL_DEFAULT: float = 0.0
STREAM_EDIT_RETRY_ATTEMPTS_DEFAULT: int = 2
STREAM_EDIT_RETRY_BACKOFF_SECONDS_DEFAULT: float = 0.5
STREAM_EDIT_RETRY_BACKOFF_MAX_SECONDS: float = 8.0
FIRST_VISIBLE_UPDATE_TARGET_SECONDS: float = 2.0
TYPING_INDICATOR_ENABLED_DEFAULT = True
TYPING_INDICATOR_INTERVAL_SECONDS_DEFAULT: float = 4.0
TYPING_INDICATOR_MIN_INTERVAL_SECONDS: float = 0.5
CLAUDE_STALE_RESUME_ERROR_HINTS: tuple[str, ...] = (
    "state db missing rollout path for thread",
    "missing rollout path for thread",
)
CLAUDE_NO_LAST_AGENT_MESSAGE_ERROR_HINTS: tuple[str, ...] = (
    "no last agent message",
    "missing last agent message",
    "no last assistant message",
    "missing last assistant message",
    "missing-last-agent-message",
)
TRANSCRIPT_DIR = Path("transcripts")
TRANSCRIPT_ENTRY_SEPARATOR = "<!-- TG-CLI-TRANSCRIPT-ENTRY-SEPARATOR -->"
TRANSCRIPT_SECRET_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\b(?:AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9]{20,}|gh[opusr]_[A-Za-z0-9_]{20,})\b"
        ),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(
            r"(?i)(?:\b(?:api[_-]?key|api[_-]?token|secret|access[_-]?token|bearer)\b)\s*[:=]\s*[\"']?[A-Za-z0-9._-]{12,}"
        ),
        "[REDACTED_SECRET]",
    ),
)
TRANSCRIPT_MARKDOWN_CONTROL_CHARS = re.compile(r"([\\`*_{}\[\]()#+.!~>|\-])")
UNSUPPORTED_ATTACHMENT_TRANSCRIPT_PLACEHOLDER = (
    "[Unsupported attachment content omitted from transcript.]"
)
SUPPORTED_IMAGE_MIME_PREFIX = "image/"
IMAGE_TEXT_REQUEST_RE = re.compile(
    r"\b(image|photo|picture|screenshot|visual|diagram|chart|scan|graph)\b"
)
VISION_UNAVAILABLE_RE = re.compile(r"i (can.?t|cannot) see the image", re.IGNORECASE)
UNSUPPORTED_ATTACHMENT_MESSAGE = (
    "Unsupported attachment type. Claude supports only photos and image documents."
)
GENERATED_IMAGE_PATH_CONTRACT_KEY = "TG_CLI_GENERATED_IMAGE_PATH"
GENERATED_IMAGE_PATH_CONTRACT_RE = re.compile(
    rf"^[ \t]*{GENERATED_IMAGE_PATH_CONTRACT_KEY}[ \t]*=[ \t]*([^\r\n]+?)[ \t]*$",
    re.MULTILINE,
)
SUPPORTED_GENERATED_IMAGE_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
)
GENERATED_IMAGE_USER_FAILURE_SEND = (
    "Generated image could not be delivered. Please try again."
)
TELEGRAM_MEDIA_GROUP_MAX_ITEMS = 10
_CLAUDE_SESSIONS: dict[str, str] = {}
_CONVERSATION_SESSIONS: dict[str, list["ConversationTurn"]] = {}
_ACTIVE_SCOPE_SESSIONS: dict[str, str] = {}
_KNOWN_SCOPE_SESSIONS: dict[str, set[str]] = {}
SESSION_STATE_SCHEMA_VERSION = 1
DEFAULT_SCOPE_SESSION_NAME = "default"
NEW_SCOPE_SESSION_PREFIX = "session"
SESSION_NAME_MAX_LENGTH = 64
SESSION_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


class ScopeSessionState(TypedDict):
    """Persisted Claude session metadata for one scope."""

    schema_version: int
    claude_thread_id: str


class ConversationTurn(TypedDict):
    """A single persisted conversation turn in channel memory."""

    role: str
    content: str
    timestamp: str
    source_message_id: str


SESSION_COMMAND_USAGE = (
    "Session command syntax:\n"
    "/new\n"
    "/reset\n"
    "/session <name>\n"
    "/list-sessions"
)
SESSION_COMMAND_UNKNOWN_MESSAGE = (
    "Unknown session command. "
    f"{SESSION_COMMAND_USAGE}"
)
SESSION_COMMAND_NOT_IMPLEMENTED_MESSAGE = (
    "Session control commands are recognized, but execution is not implemented yet."
)
SESSION_COMMAND_INVALID_NAME_MESSAGE = (
    "Invalid /session name. Use 1-64 chars with letters, numbers, hyphen, or underscore."
)
SESSION_LIST_EMPTY_MESSAGE = (
    "No named sessions found in this scope.\n"
    "Active session: default"
)
SESSION_RESET_SUCCESS_MESSAGE = (
    "Reset complete. All sessions for this scope were cleared.\n"
    "Active session: default"
)


class SessionControlCommand(TypedDict):
    """Parsed session control command details."""

    action: str
    name: str | None


def _validate_session_name(session_name: str) -> str | None:
    """Validate a session name and return an explicit error message when invalid."""
    if not session_name:
        return SESSION_COMMAND_INVALID_NAME_MESSAGE
    if len(session_name) > SESSION_NAME_MAX_LENGTH:
        return SESSION_COMMAND_INVALID_NAME_MESSAGE
    if SESSION_NAME_PATTERN.fullmatch(session_name) is None:
        return SESSION_COMMAND_INVALID_NAME_MESSAGE
    return None


def _get_channel_session_key(chat: str | int, event: Any) -> str:
    """Derive a stable per-chat-plus-sender session key for an incoming event."""
    resolved_chat = _resolve_event_chat_target(chat, event)
    sender_id = _resolve_sender_id_for_allowlist(event)
    resolved_sender = str(sender_id) if sender_id is not None else "unknown"
    return f"channel:{resolved_chat}:sender:{resolved_sender}"


def _get_channel_session_history(session_key: str) -> list[ConversationTurn]:
    """Return ordered conversation turns for a channel session key."""
    return _CONVERSATION_SESSIONS.setdefault(session_key, [])


def _scope_session_names(scope_key: str) -> set[str]:
    """Return known session names for a scope, including the default session."""
    names = _KNOWN_SCOPE_SESSIONS.setdefault(scope_key, set())
    names.add(DEFAULT_SCOPE_SESSION_NAME)
    return names


def _get_active_scope_session_name(scope_key: str) -> str:
    """Return the active session name for a scope."""
    active = _ACTIVE_SCOPE_SESSIONS.get(scope_key, DEFAULT_SCOPE_SESSION_NAME)
    _scope_session_names(scope_key).add(active)
    return active


def _scope_session_runtime_key(scope_key: str, session_name: str) -> str:
    """Return the runtime key used for in-memory and persisted session state."""
    if session_name == DEFAULT_SCOPE_SESSION_NAME:
        return scope_key
    return f"{scope_key}:session:{session_name}"


def _get_active_channel_session_key(scope_key: str) -> str:
    """Return the runtime key for the active session in a scope."""
    active_session_name = _get_active_scope_session_name(scope_key)
    return _scope_session_runtime_key(scope_key, active_session_name)


def _activate_scope_session(scope_key: str, session_name: str) -> str:
    """Activate a named session for a scope and return the normalized name."""
    normalized_name = session_name.strip()
    if not normalized_name:
        raise ValueError("Session name must not be empty.")
    _scope_session_names(scope_key).add(normalized_name)
    _ACTIVE_SCOPE_SESSIONS[scope_key] = normalized_name
    return normalized_name


def _create_new_scope_session(scope_key: str) -> str:
    """Create and activate a unique session name for a scope."""
    names = _scope_session_names(scope_key)
    while True:
        candidate = f"{NEW_SCOPE_SESSION_PREFIX}-{uuid.uuid4().hex[:8]}"
        if candidate not in names:
            break
    return _activate_scope_session(scope_key, candidate)


def _format_scope_session_list(scope_key: str) -> str:
    """Return a deterministic, Telegram-readable session list for one scope."""
    active_session = _get_active_scope_session_name(scope_key)
    known_sessions = sorted(
        name for name in _scope_session_names(scope_key) if name != DEFAULT_SCOPE_SESSION_NAME
    )
    if not known_sessions:
        return SESSION_LIST_EMPTY_MESSAGE

    lines = ["Sessions in this scope:"]
    default_line = "- default"
    if active_session == DEFAULT_SCOPE_SESSION_NAME:
        default_line = f"{default_line} (active)"
    lines.append(default_line)
    for session_name in known_sessions:
        line = f"- {session_name}"
        if session_name == active_session:
            line = f"{line} (active)"
        lines.append(line)
    return "\n".join(lines)


def _scope_runtime_keys(scope_key: str) -> set[str]:
    """Return all known runtime keys associated with a scope."""
    runtime_keys = {scope_key}
    for session_name in _scope_session_names(scope_key):
        runtime_keys.add(_scope_session_runtime_key(scope_key, session_name))

    prefix = f"{scope_key}:session:"
    for cache in (_CONVERSATION_SESSIONS, _CLAUDE_SESSIONS):
        runtime_keys.update(
            key for key in cache if key == scope_key or key.startswith(prefix)
        )
    return runtime_keys


def _reset_scope_sessions(scope_key: str) -> None:
    """Clear in-memory and persisted session state for one scope."""
    runtime_keys = _scope_runtime_keys(scope_key)
    for runtime_key in runtime_keys:
        _CONVERSATION_SESSIONS.pop(runtime_key, None)
        _CLAUDE_SESSIONS.pop(runtime_key, None)
        _clear_persisted_claude_session_thread(runtime_key)
    _ACTIVE_SCOPE_SESSIONS.pop(scope_key, None)
    _KNOWN_SCOPE_SESSIONS.pop(scope_key, None)


def _get_session_storage_dir() -> Path:
    """Return the root directory used for per-scope persisted session files."""
    return config_module.CONFIG_DIR / "sessions"


def _scope_session_file_path(session_key: str) -> Path:
    """Return the persisted state file path for a scope key."""
    scope_digest = hashlib.sha256(session_key.encode("utf-8")).hexdigest()
    return _get_session_storage_dir() / f"scope-{scope_digest}.json"


def _load_persisted_claude_session_thread(session_key: str) -> str | None:
    """Load persisted Claude thread id for a scope, if present."""
    session_path = _scope_session_file_path(session_key)
    if not session_path.exists():
        return None

    try:
        raw_payload = session_path.read_text(encoding="utf-8")
        parsed = json.loads(raw_payload)
    except Exception as exc:
        raise RuntimeError(
            f"Session storage read failed for scope '{session_key}': {exc}"
        ) from exc

    if not isinstance(parsed, dict):
        raise RuntimeError(
            f"Session storage read failed for scope '{session_key}': invalid payload type"
        )

    thread_id = parsed.get("claude_thread_id")
    if thread_id is None:
        return None
    if not isinstance(thread_id, str) or not thread_id.strip():
        raise RuntimeError(
            f"Session storage read failed for scope '{session_key}': invalid claude_thread_id"
        )
    return thread_id


def _persist_claude_session_thread(session_key: str, thread_id: str) -> None:
    """Persist Claude thread id for a scope using an atomic file replace."""
    storage_dir = _get_session_storage_dir()
    session_path = _scope_session_file_path(session_key)
    storage_dir.mkdir(parents=True, exist_ok=True)
    payload: ScopeSessionState = {
        "schema_version": SESSION_STATE_SCHEMA_VERSION,
        "claude_thread_id": thread_id,
    }
    serialized = json.dumps(payload, ensure_ascii=True, sort_keys=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=storage_dir,
            prefix=f"{session_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)
            temp_file.write(serialized)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, session_path)
    except Exception as exc:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Session storage write failed for scope '{session_key}': {exc}"
        ) from exc


def _clear_persisted_claude_session_thread(session_key: str) -> None:
    """Delete persisted Claude thread id for a scope if it exists."""
    session_path = _scope_session_file_path(session_key)
    try:
        session_path.unlink(missing_ok=True)
    except Exception as exc:
        raise RuntimeError(
            f"Session storage delete failed for scope '{session_key}': {exc}"
        ) from exc


def _append_channel_turn(
    session_key: str,
    role: str,
    content: str,
    source_message_id: int | str | None,
) -> None:
    """Append one ordered turn into the per-channel session."""
    turns = _CONVERSATION_SESSIONS.setdefault(session_key, [])
    turns.append(
        {
            "role": role,
            "content": content,
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            "source_message_id": str(source_message_id)
            if source_message_id is not None
            else "unknown",
        }
    )
    _trim_conversation_turns(turns, _get_conversation_turn_window())


def _get_transcript_chat_id(chat: str | int, event: Any) -> str:
    """Resolve a transcript channel id from an event and chat fallback."""
    event_chat_id = getattr(event.message, "chat_id", None)
    if event_chat_id is not None:
        return str(event_chat_id)
    return str(chat)


def _get_transcript_path(chat: str | int, event: Any) -> Path:
    """Return the transcript file path for a channel."""
    chat_id = _get_transcript_chat_id(chat, event)
    return TRANSCRIPT_DIR / f"channel-{chat_id}.md"


def _split_transcript_entries(raw_transcript: str) -> list[str]:
    """Split a transcript file into stable entry chunks using a fixed separator."""
    return [
        entry.strip()
        for entry in raw_transcript.split(TRANSCRIPT_ENTRY_SEPARATOR)
        if entry.strip()
    ]


def _log_value_for_output(value: Any) -> str:
    """Return a compact string representation for structured logging."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _emit_structured_log(event: str, **fields: Any) -> None:
    """Emit a flat key-value structured log line."""
    parts = [event]
    for key, value in fields.items():
        parts.append(f"{key}={_log_value_for_output(value)}")
    click.echo(" ".join(parts))


def _normalize_stream_failure_category(detail: str | BaseException | None) -> str:
    """Return a stable stream failure category for telemetry."""
    if isinstance(detail, BaseException):
        if _is_rate_limit_error(detail):
            return "rate-limit"
        normalized = str(detail).lower()
    else:
        normalized = str(detail or "").lower()

    if not normalized:
        return "unknown"
    if "flood_wait" in normalized or "rate limit" in normalized or "too many requests" in normalized:
        return "rate-limit"
    if (
        "auth" in normalized
        or "unauthorized" in normalized
        or "forbidden" in normalized
        or "not authenticated" in normalized
    ):
        return "auth"
    if _is_stale_claude_resume_error(normalized) or _is_missing_last_agent_message_error(normalized):
        return "stale-session"
    return "unknown"


def _emit_stream_reliability_event(
    event_name: str,
    chat: str | int,
    source_message_id: str | int | None,
    stream_reply_id: Any | None,
    failure_category: str | None = None,
) -> None:
    """Emit one reliability event/counter with correlation identifiers."""
    fields: dict[str, Any] = {
        "channel": chat,
        "source_message_id": source_message_id,
        "stream_reply_id": stream_reply_id,
        "counter_delta": 1,
    }
    if failure_category is not None:
        fields["failure_category"] = failure_category
    _emit_structured_log(event_name, **fields)


def _format_transcript_content(content: str) -> str:
    """Return deterministic markdown-safe block content for transcript entries."""
    content = _sanitize_transcript_content(content)
    split_lines = content.splitlines()
    if not split_lines:
        split_lines = [""]
    return "\n".join(f"  {line}" for line in split_lines)


def _redact_transcript_secrets(content: str) -> str:
    """Replace known secret/token patterns with redacted placeholders."""
    redacted = content
    for pattern, replacement in TRANSCRIPT_SECRET_REDACTIONS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def _escape_markdown_control_chars(content: str) -> str:
    """Escape markdown control characters that can alter block structure."""
    return TRANSCRIPT_MARKDOWN_CONTROL_CHARS.sub(r"\\\1", content)


def _sanitize_transcript_content(content: str) -> str:
    """Redact secrets and escape markdown control characters."""
    content_to_sanitize = content or ""
    return _escape_markdown_control_chars(_redact_transcript_secrets(content_to_sanitize))


def _transcript_content_for_event(event: Any, message_text: str | None) -> str:
    """Return transcript-safe text for user messages, with explicit placeholders."""
    media = getattr(event.message, "media", None)
    if media is None:
        return message_text or ""

    if _is_supported_image_media(media):
        return message_text or ""

    return UNSUPPORTED_ATTACHMENT_TRANSCRIPT_PLACEHOLDER


def _append_transcript_entry(
    chat: str | int,
    event: Any,
    role: str,
    content: str,
    source_message_id: int | str | None,
) -> None:
    """Append one deterministic transcript entry to channel log file."""
    transcript_path = _get_transcript_path(chat, event)
    transcript_path.parent.mkdir(parents=True, exist_ok=True)

    channel_id = _get_transcript_chat_id(chat, event)
    safe_source_id = str(source_message_id) if source_message_id is not None else "unknown"
    timestamp = datetime.now(tz=timezone.utc).isoformat()

    entry = (
        f"timestamp_utc: {timestamp}\n"
        f"role: {role}\n"
        f"channel_id: {channel_id}\n"
        f"message_id: {safe_source_id}\n"
        "content: |\n"
        f"{_format_transcript_content(content)}\n"
        f"{TRANSCRIPT_ENTRY_SEPARATOR}\n"
    )

    with open(transcript_path, "a", encoding="utf-8") as transcript_file:
        transcript_file.write(entry)

    _emit_structured_log(
        "transcript_append",
        channel=channel_id,
        source_message_id=safe_source_id,
        role=role,
    )


def _get_conversation_turn_window() -> int:
    """Resolve the max non-system turns to keep per channel."""
    configured = resolve_config_value("conversation_turn_window")
    if configured is None:
        return CONVERSATION_TURN_WINDOW_DEFAULT
    try:
        max_turns = int(configured)
    except (TypeError, ValueError):
        return CONVERSATION_TURN_WINDOW_DEFAULT
    if max_turns <= 0:
        return CONVERSATION_TURN_WINDOW_DEFAULT
    return max_turns


def _trim_conversation_turns(
    turns: list[ConversationTurn],
    max_turns: int,
) -> None:
    """Trim the oldest non-system turns from history to enforce the window."""
    if max_turns <= 0:
        return

    non_system_indices = [
        index for index, turn in enumerate(turns) if turn["role"] != "system"
    ]
    if len(non_system_indices) <= max_turns:
        return

    remove_count = len(non_system_indices) - max_turns
    remove_indices = set(non_system_indices[:remove_count])
    turns[:] = [
        turn for index, turn in enumerate(turns) if index not in remove_indices
    ]


def _conversation_turns_for_claude(session_key: str) -> str:
    """Build deterministic turn text for Claude context."""
    turns = _get_channel_session_history(session_key)
    if not turns:
        return ""

    lines: list[str] = []
    for turn in turns:
        role = turn["role"]
        if role == "system":
            label = "System"
        elif role == "assistant":
            label = "Assistant"
        elif role == "user":
            label = "User"
        else:
            label = role.title()
        lines.append(f"{label}: {turn['content']}")
    return "\n".join(lines)


def _thread_id_from_claude_output(output: str) -> str | None:
    """Extract a session/thread ID from JSON output."""
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue

        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue

        # Claude CLI JSON output uses "session_id"
        session_id = payload.get("session_id")
        if isinstance(session_id, str) and session_id.strip():
            return session_id

        # Legacy Claude format
        thread_id = payload.get("thread_id")
        if payload.get("type") == "thread.started" and isinstance(thread_id, str):
            return thread_id

    return None


def _is_stale_claude_resume_error(detail: str) -> bool:
    """Return true for known stale-thread resume failures."""
    normalized = detail.lower()
    return any(hint in normalized for hint in CLAUDE_STALE_RESUME_ERROR_HINTS)


def _is_missing_last_agent_message_error(detail: str) -> bool:
    """Return true when Claude failed to produce a last assistant message."""
    normalized = detail.lower()
    return any(hint in normalized for hint in CLAUDE_NO_LAST_AGENT_MESSAGE_ERROR_HINTS)


def _is_supported_image_media(media: Any) -> bool:
    """Return true when message media is a supported image attachment."""
    photo = getattr(media, "photo", None)
    if photo is not None:
        return True

    document = getattr(media, "document", None)
    if document is None:
        return False

    mime_type = getattr(document, "mime_type", None)
    return isinstance(mime_type, str) and mime_type.lower().startswith(SUPPORTED_IMAGE_MIME_PREFIX)


def _is_image_text_request(message_text: str | None = None) -> bool:
    """Return true when text likely asks for image-specific analysis."""
    if not message_text:
        return False
    return IMAGE_TEXT_REQUEST_RE.search(message_text.lower()) is not None


def _is_vision_model_unavailable(response: str | None) -> bool:
    """Detect a common Claude image limitation response."""
    if not response:
        return False
    normalized = response.lower().replace("’", "'")
    return VISION_UNAVAILABLE_RE.search(normalized) is not None


def _extract_generated_image_paths(output: str | None) -> list[str]:
    """Extract generated-image paths from the canonical model output contract."""
    if not output:
        return []

    paths: list[str] = []
    for match in GENERATED_IMAGE_PATH_CONTRACT_RE.finditer(output):
        path = match.group(1).strip()
        if len(path) >= 2 and path[0] == path[-1] and path[0] in {"'", '"'}:
            path = path[1:-1].strip()
        if path:
            paths.append(path)

    return paths


def _extract_generated_image_path(output: str | None) -> str | None:
    """Extract the last generated-image path from model output contract."""
    paths = _extract_generated_image_paths(output)
    if not paths:
        return None
    return paths[-1]


def _resolve_generated_image_path(path: str | None) -> tuple[str | None, str | None]:
    """Normalize and validate a generated-image contract path for local file use."""
    if path is None:
        return None, "Generated image path is missing."

    candidate = path.strip()
    if not candidate:
        return None, "Generated image path is empty."

    resolved_path = Path(candidate).expanduser().resolve(strict=False)
    if not resolved_path.exists():
        return None, f"Generated image file not found: {resolved_path}"
    if not resolved_path.is_file():
        return None, f"Generated image path is not a file: {resolved_path}"
    if not os.access(resolved_path, os.R_OK):
        return None, f"Generated image file is not readable: {resolved_path}"

    guessed_mime, _ = mimetypes.guess_type(str(resolved_path))
    extension = resolved_path.suffix.lower()
    if not (
        guessed_mime is not None
        and guessed_mime.startswith(SUPPORTED_IMAGE_MIME_PREFIX)
        and extension in SUPPORTED_GENERATED_IMAGE_EXTENSIONS
    ):
        supported_extensions = ", ".join(SUPPORTED_GENERATED_IMAGE_EXTENSIONS)
        detected_extension = extension if extension else "[none]"
        return (
            None,
            "Unsupported generated image file type "
            f"'{detected_extension}'. Supported types: {supported_extensions}",
        )

    return str(resolved_path), None


def _generated_image_failure_user_message(validation_error: str | None = None) -> str:
    """Return safe chat-visible text for generated image attachment failures."""
    if validation_error is None:
        return GENERATED_IMAGE_USER_FAILURE_SEND

    normalized = validation_error.lower()
    if "file not found" in normalized:
        return "Generated image could not be delivered because the file was not found."
    if "not readable" in normalized:
        return "Generated image could not be delivered because the file is not readable."
    if "unsupported generated image file type" in normalized:
        supported_extensions = ", ".join(SUPPORTED_GENERATED_IMAGE_EXTENSIONS)
        return (
            "Generated image could not be delivered because the format is unsupported. "
            f"Supported formats: {supported_extensions}."
        )
    return "Generated image could not be delivered due to validation failure."


def _chunk_generated_image_paths(
    image_paths: list[str], chunk_size: int = TELEGRAM_MEDIA_GROUP_MAX_ITEMS
) -> Iterator[list[str]]:
    """Yield generated image paths in stable, fixed-size chunks."""
    if chunk_size <= 0:
        chunk_size = TELEGRAM_MEDIA_GROUP_MAX_ITEMS
    for start in range(0, len(image_paths), chunk_size):
        yield image_paths[start : start + chunk_size]


async def _remove_stream_placeholder_message(
    client: TelegramClient,
    chat: str | int,
    stream_reply_message_id: Any | None,
) -> None:
    """Best-effort cleanup of stream placeholder text after attachment replies."""
    if stream_reply_message_id is None:
        return

    delete_messages = getattr(client, "delete_messages", None)
    if not callable(delete_messages):
        return

    try:
        deletion_result = delete_messages(chat, [stream_reply_message_id])
        if asyncio.iscoroutine(deletion_result):
            await deletion_result
    except Exception as exc:
        click.echo(f"Failed to remove stream placeholder message: {exc}", err=True)


def _get_stream_edit_min_interval_seconds() -> float:
    """Return the minimum interval between stream edit requests in seconds."""
    configured = resolve_config_value("stream_edit_min_interval_seconds")
    if configured is None:
        return STREAM_EDIT_MIN_INTERVAL_DEFAULT
    try:
        interval = float(configured)
    except (TypeError, ValueError):
        return STREAM_EDIT_MIN_INTERVAL_DEFAULT
    if interval < 0:
        return STREAM_EDIT_MIN_INTERVAL_DEFAULT
    return interval


def _get_stream_edit_retry_attempts() -> int:
    """Return retry attempts for rate-limited stream edits."""
    configured = resolve_config_value("stream_edit_retry_attempts")
    if configured is None:
        return STREAM_EDIT_RETRY_ATTEMPTS_DEFAULT
    try:
        retries = int(configured)
    except (TypeError, ValueError):
        return STREAM_EDIT_RETRY_ATTEMPTS_DEFAULT
    if retries < 1:
        return STREAM_EDIT_RETRY_ATTEMPTS_DEFAULT
    return retries


def _get_stream_edit_backoff_seconds() -> float:
    """Return base backoff seconds for retrying stream edit requests."""
    configured = resolve_config_value("stream_edit_retry_backoff_seconds")
    if configured is None:
        return STREAM_EDIT_RETRY_BACKOFF_SECONDS_DEFAULT
    try:
        delay = float(configured)
    except (TypeError, ValueError):
        return STREAM_EDIT_RETRY_BACKOFF_SECONDS_DEFAULT
    if delay < 0:
        return STREAM_EDIT_RETRY_BACKOFF_SECONDS_DEFAULT
    return delay


def _get_typing_indicator_enabled() -> bool:
    """Return whether listener should emit typing activity during generation."""
    configured = resolve_config_value("typing_indicator_enabled")
    if configured is None:
        _emit_structured_log(
            "typing_indicator_config_fallback",
            key="typing_indicator_enabled",
            reason="missing",
            configured_value=None,
            fallback_value=TYPING_INDICATOR_ENABLED_DEFAULT,
        )
        return TYPING_INDICATOR_ENABLED_DEFAULT

    normalized = configured.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    _emit_structured_log(
        "typing_indicator_config_fallback",
        key="typing_indicator_enabled",
        reason="invalid_boolean",
        configured_value=configured,
        fallback_value=TYPING_INDICATOR_ENABLED_DEFAULT,
    )
    return TYPING_INDICATOR_ENABLED_DEFAULT


def _get_typing_indicator_interval_seconds() -> float:
    """Return typing-activity refresh interval in seconds."""
    configured = resolve_config_value("typing_indicator_interval_seconds")
    if configured is None:
        _emit_structured_log(
            "typing_indicator_config_fallback",
            key="typing_indicator_interval_seconds",
            reason="missing",
            configured_value=None,
            fallback_value=TYPING_INDICATOR_INTERVAL_SECONDS_DEFAULT,
        )
        return TYPING_INDICATOR_INTERVAL_SECONDS_DEFAULT
    try:
        interval = float(configured)
    except (TypeError, ValueError):
        _emit_structured_log(
            "typing_indicator_config_fallback",
            key="typing_indicator_interval_seconds",
            reason="invalid_number",
            configured_value=configured,
            fallback_value=TYPING_INDICATOR_INTERVAL_SECONDS_DEFAULT,
        )
        return TYPING_INDICATOR_INTERVAL_SECONDS_DEFAULT
    if interval <= 0:
        _emit_structured_log(
            "typing_indicator_config_fallback",
            key="typing_indicator_interval_seconds",
            reason="non_positive",
            configured_value=interval,
            fallback_value=TYPING_INDICATOR_INTERVAL_SECONDS_DEFAULT,
        )
        return TYPING_INDICATOR_INTERVAL_SECONDS_DEFAULT
    return max(interval, TYPING_INDICATOR_MIN_INTERVAL_SECONDS)


def _extract_flood_wait_seconds(exc: BaseException) -> float | None:
    seconds = cast(Optional[float | int], getattr(exc, "seconds", None))
    if isinstance(seconds, (int, float)) and seconds > 0:
        return float(seconds)

    match = re.search(r"flood_wait_(\d+)", str(exc).lower())
    if match is None:
        return None

    return float(int(match.group(1)))


def _is_rate_limit_error(exc: BaseException) -> bool:
    error_name = type(exc).__name__.lower()
    error_text = str(exc).lower()
    return ("flood" in error_name and "wait" in error_name) or (
        "flood_wait" in error_text and "flood" in error_text
    )


def _format_stream_edit_failure_reason(exc: BaseException) -> str:
    message = str(exc)
    if message:
        return message
    return type(exc).__name__


def _stream_edit_retry_wait_seconds(
    exc: BaseException,
    attempt_index: int,
    base_backoff_seconds: float,
) -> float:
    wait = _extract_flood_wait_seconds(exc)
    if wait is not None:
        return max(wait, 0.0)

    exponential_delay = base_backoff_seconds * (2**attempt_index)
    return cast(float, min(exponential_delay, STREAM_EDIT_RETRY_BACKOFF_MAX_SECONDS))


async def _edit_stream_reply_with_retries(
    client: TelegramClient,
    chat: str | int,
    stream_reply_id: Any,
    text: str,
    min_interval_seconds: float,
    max_retries: int,
    base_backoff_seconds: float,
    source_message_id: str | int | None = None,
) -> str | None:
    """Attempt to update one placeholder message with bounded retry behavior.

    Returns a failure reason string when stream edits cannot continue.
    """
    _emit_structured_log(
        "stream_edit_start",
        channel=chat,
        source_message_id=source_message_id,
        stream_reply_id=stream_reply_id,
        max_retries=max_retries,
    )

    last_exception: BaseException | None = None
    for attempt_index in range(max_retries):
        attempt = attempt_index + 1
        _emit_structured_log(
            "stream_edit_attempt",
            attempt=attempt,
            channel=chat,
            source_message_id=source_message_id,
            stream_reply_id=stream_reply_id,
        )
        if min_interval_seconds > 0:
            await asyncio.sleep(min_interval_seconds)

        try:
            await client.edit_message(chat, stream_reply_id, text)
            _emit_structured_log(
                "stream_edit_success",
                attempt=attempt,
                channel=chat,
                source_message_id=source_message_id,
                stream_reply_id=stream_reply_id,
            )
            return None
        except Exception as exc:
            last_exception = exc
            error_class = type(exc).__name__
            if not _is_rate_limit_error(exc):
                reason = _format_stream_edit_failure_reason(exc)
                failure_category = _normalize_stream_failure_category(exc)
                _emit_structured_log(
                    "stream_edit_terminal_error",
                    attempt=attempt,
                    channel=chat,
                    source_message_id=source_message_id,
                    stream_reply_id=stream_reply_id,
                    terminal_error_class=error_class,
                    reason=reason,
                    failure_category=failure_category,
                )
                _emit_stream_reliability_event(
                    "stream_failure",
                    chat,
                    source_message_id,
                    stream_reply_id,
                    failure_category=failure_category,
                )
                click.echo(f"Failed to edit stream reply message: {exc}", err=True)
                return reason

            if attempt_index + 1 >= max_retries:
                reason = _format_stream_edit_failure_reason(exc)
                failure_category = _normalize_stream_failure_category(exc)
                _emit_structured_log(
                    "stream_edit_terminal_error",
                    attempt=attempt,
                    channel=chat,
                    source_message_id=source_message_id,
                    stream_reply_id=stream_reply_id,
                    terminal_error_class=error_class,
                    reason="retry_exhausted",
                    failure_detail=reason,
                    failure_category=failure_category,
                )
                _emit_stream_reliability_event(
                    "stream_failure",
                    chat,
                    source_message_id,
                    stream_reply_id,
                    failure_category=failure_category,
                )
                break

            retry_wait = _stream_edit_retry_wait_seconds(
                exc,
                attempt_index,
                base_backoff_seconds,
            )
            _emit_structured_log(
                "stream_edit_retry",
                attempt=attempt,
                channel=chat,
                source_message_id=source_message_id,
                stream_reply_id=stream_reply_id,
                terminal_error_class=error_class,
                retry_wait=retry_wait,
            )
            _emit_stream_reliability_event(
                "stream_retry",
                chat,
                source_message_id,
                stream_reply_id,
                failure_category=_normalize_stream_failure_category(exc),
            )
            if retry_wait > 0:
                await asyncio.sleep(retry_wait)

    if last_exception is None:
        return None
    return _format_stream_edit_failure_reason(last_exception)


def _event_ids(event: Any) -> tuple[str, str]:
    """Return (update_id, message_id) as strings for logs."""
    update_id = getattr(event, "update_id", None)
    if update_id is None:
        update_id = getattr(event, "id", None)
    if update_id is None:
        update_id = getattr(event.message, "id", "unknown")

    message_id = getattr(event.message, "id", None)
    if message_id is None:
        message_id = "unknown"

    return str(update_id), str(message_id)


def _get_claude_timeout() -> int:
    """Resolve Claude timeout from configuration, defaulting to 20 minutes."""
    configured = resolve_config_value("claude_timeout_seconds")
    if configured is None:
        return CLAUDE_TIMEOUT_SECONDS
    try:
        timeout = int(configured)
    except (TypeError, ValueError):
        return CLAUDE_TIMEOUT_SECONDS
    if timeout <= 0:
        return CLAUDE_TIMEOUT_SECONDS
    return timeout


def _extract_claude_input(event: Any) -> tuple[str, str | None]:
    """Return message text for Claude and an optional skip reason.

    Returns (message_text, skip_reason).
    """
    message = event.message
    message_text = str(getattr(message, "text", "") or "")

    media = getattr(message, "media", None)
    if media is None:
        return message_text, None

    if _is_supported_image_media(media):
        return message_text, None

    document = getattr(media, "document", None)
    if document is not None:
        mime_type = getattr(document, "mime_type", None)
        if isinstance(mime_type, str) and mime_type.lower().startswith(
            SUPPORTED_IMAGE_MIME_PREFIX
        ):
            return message_text, None
    return "", UNSUPPORTED_ATTACHMENT_MESSAGE


def _run_claude_command(
    message_text: str | None = None,
    chat: str | int | None = None,
    dangerous: bool = False,
    attachment_path: str | None = None,
) -> str:
    """Execute the Claude CLI command, reusing per-scope sessions when possible."""
    command: list[str] = [*CLAUDE_COMMAND]
    if dangerous:
        command.append(CLAUDE_DANGEROUS_MODE_FLAG)
    command.extend(["--output-format", "json", "--verbose"])

    session_key: str | None = None
    session_thread: str | None = None
    if chat is not None:
        session_key = str(chat)
        session_thread = _CLAUDE_SESSIONS.get(session_key)
        if session_thread is None:
            session_thread = _load_persisted_claude_session_thread(session_key)
            if session_thread is not None:
                _CLAUDE_SESSIONS[session_key] = session_thread

    if session_thread is not None:
        command.extend(["--resume", session_thread])

    prompt_parts: list[str] = []
    if message_text:
        prompt_parts.append(message_text)
    if attachment_path is not None:
        prompt_parts.append(f"[Attached image: {attachment_path}]")
    prompt = " ".join(prompt_parts) if prompt_parts else ""

    if prompt:
        command.append(prompt)

    # Claude CLI refuses to run inside another Claude Code session;
    # clear the marker so it launches cleanly as a subprocess.
    # Restore real HOME for Claude CLI so it can find OAuth/Keychain credentials.
    env = {**os.environ, "CLAUDECODE": ""}
    real_home = os.environ.get("TG_CLI_REAL_HOME")
    if real_home:
        env["HOME"] = real_home

    def _run_command(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=_get_claude_timeout(),
                env=env,
            )
        except subprocess.TimeoutExpired as e:
            raise RuntimeError(
                f"Claude command timed out after {_get_claude_timeout()}s."
            ) from e
        except Exception as e:
            raise RuntimeError(f"Claude execution failed: {e}") from e

    def _failure_detail(result: subprocess.CompletedProcess[str]) -> str:
        stderr_text = result.stderr.strip() if result.stderr else ""
        stdout_text = result.stdout.strip() if result.stdout else ""
        if stderr_text and stdout_text:
            return f"{stderr_text}\n{stdout_text}"
        if stderr_text:
            return stderr_text
        if stdout_text:
            return stdout_text
        return "no output"

    result = _run_command(command)

    if (
        result.returncode != 0
        and session_key is not None
        and session_thread is not None
    ):
        failure_detail = _failure_detail(result)
        reset_reason: str | None = None
        if _is_stale_claude_resume_error(failure_detail):
            reset_reason = "stale_rollout_path"
        elif _is_missing_last_agent_message_error(failure_detail):
            reset_reason = "missing_last_agent_message"

        if reset_reason is not None:
            _emit_structured_log(
                "claude_resume_reset",
                channel=session_key,
                reason=reset_reason,
                thread_id=session_thread,
            )
            _CLAUDE_SESSIONS.pop(session_key, None)
            _clear_persisted_claude_session_thread(session_key)
            # Retry without --resume
            retry_command = [arg for arg in command if arg != "--resume" and arg != session_thread]
            result = _run_command(retry_command)

    if result.returncode != 0:
        detail = _failure_detail(result)
        raise RuntimeError(
            f"Claude exited with code {result.returncode}: {detail}"
        )

    # Parse JSON output from Claude CLI to extract the response and session ID.
    # Claude CLI --output-format json returns a JSON array of event objects.
    # The final element with type "result" contains the response text and session_id.
    stdout = result.stdout.strip()
    response = ""
    try:
        payload = json.loads(stdout)
        if isinstance(payload, list):
            for entry in payload:
                if isinstance(entry, dict) and entry.get("type") == "result":
                    response = str(entry.get("result", "")).strip()
                    new_session_id = entry.get("session_id")
                    if new_session_id and chat is not None:
                        session_key = str(chat)
                        _CLAUDE_SESSIONS[session_key] = new_session_id
                        _persist_claude_session_thread(session_key, new_session_id)
                    break
        elif isinstance(payload, dict):
            response = str(payload.get("result", "")).strip()
            new_session_id = payload.get("session_id")
            if new_session_id and chat is not None:
                session_key = str(chat)
                _CLAUDE_SESSIONS[session_key] = new_session_id
                _persist_claude_session_thread(session_key, new_session_id)
    except json.JSONDecodeError:
        # If not valid JSON, treat stdout as plain text response.
        response = stdout

    if not response:
        raise RuntimeError("Claude returned no response.")
    return response


def _run_claude_command_stream(
    message_text: str | None = None,
    chat: str | int | None = None,
    dangerous: bool = False,
    attachment_path: str | None = None,
) -> Iterator[ModelStreamEvent]:
    """Adapt the blocking Claude command into streaming events."""
    client = NonStreamingModelAdapter("claude", _run_claude_command)
    yield from client.stream(
        message_text=message_text,
        chat=chat,
        dangerous=dangerous,
        attachment_path=attachment_path,
    )


def _assemble_claude_stream_response(
    stream: Iterable[ModelStreamEvent],
    on_chunk: Callable[[str], None] | None = None,
    on_completion: Callable[[str], None] | None = None,
) -> str:
    """Assemble the canonical model output from streaming events.

    The final text is built from ordered ``chunk`` events. ``completion`` events
    act as a stream terminator and optional completion callback trigger.
    """
    chunks: list[str] = []
    completion_seen = False

    for event in stream:
        if event.event_type == "completion":
            completion_seen = True
            if on_completion is not None:
                on_completion("".join(chunks))
            break

        if event.event_type == "chunk":
            chunks.append(event.text)
            if on_chunk is not None:
                on_chunk(event.text)

    if not completion_seen:
        raise ModelStreamError("claude", "Model stream ended without completion.")

    return "".join(chunks)


async def _iter_model_stream_events(
    stream: Iterable[ModelStreamEvent],
) -> AsyncIterable[ModelStreamEvent]:
    """Yield model events without blocking the event loop on sync generators."""
    queue: asyncio.Queue[tuple[str, ModelStreamEvent | BaseException | None]] = (
        asyncio.Queue()
    )
    loop = asyncio.get_running_loop()

    def _produce() -> None:
        try:
            for event in stream:
                loop.call_soon_threadsafe(queue.put_nowait, ("event", event))
        except BaseException as exc:
            loop.call_soon_threadsafe(queue.put_nowait, ("error", exc))
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, ("done", None))

    producer_thread = threading.Thread(target=_produce, daemon=True)
    producer_thread.start()

    while True:
        event_type, payload = await queue.get()
        if event_type == "event":
            if isinstance(payload, ModelStreamEvent):
                yield payload
            continue
        if event_type == "error":
            if isinstance(payload, BaseException):
                raise payload
            raise RuntimeError("Model stream producer failed with unknown error.")
        break


async def _emit_typing_indicator_until_stopped(
    client: TelegramClient,
    chat: str | int,
    stop_event: asyncio.Event,
    interval_seconds: float,
) -> None:
    """Emit Telegram typing activity on an interval until stopped."""
    if hasattr(client, "action"):
        while not stop_event.is_set():
            try:
                async with client.action(chat, "typing"):
                    await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                continue
            except Exception as exc:
                click.echo(f"Failed to emit typing activity: {exc}", err=True)
                return
        return

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue


async def _stream_claude_response_with_edits(
    stream: Iterable[ModelStreamEvent],
    client: TelegramClient,
    chat: str | int,
    stream_reply_id: Any | None,
    source_message_id: str | int | None,
    request_start_time_seconds: float | None = None,
) -> tuple[str, str, str | None]:
    """Consume a model stream, updating one Telegram reply message in-place.

    Telemetry fields:
    - ``stream_first_chunk_latency``: stream-start -> first chunk arrival
    - ``stream_first_visible_update_latency``: request-start -> first successful edit
    """
    chunks: list[str] = []
    completion_seen = False
    completion_text = ""
    latest_edit = ""
    stream_edit_error: str | None = None
    min_interval_seconds = _get_stream_edit_min_interval_seconds()
    max_retries = _get_stream_edit_retry_attempts()
    backoff_seconds = _get_stream_edit_backoff_seconds()

    _emit_structured_log(
        "stream_start",
        channel=chat,
        source_message_id=source_message_id,
        stream_reply_id=stream_reply_id,
    )
    stream_start_time = time.perf_counter()
    first_visible_update_reference_time = (
        request_start_time_seconds
        if request_start_time_seconds is not None
        else stream_start_time
    )
    first_chunk_latency_logged = False
    first_visible_update_logged = False

    chunk_index = 0

    async for event in _iter_model_stream_events(stream):
        if event.event_type == "completion":
            completion_seen = True
            completion_text = event.text
            final_text = completion_text if completion_text else "".join(chunks)
            _emit_structured_log(
                "stream_completion",
                channel=chat,
                source_message_id=source_message_id,
                stream_reply_id=stream_reply_id,
                chunk_count=chunk_index,
                final_text_length=len(final_text),
            )
            _emit_structured_log(
                "stream_end",
                channel=chat,
                source_message_id=source_message_id,
                stream_reply_id=stream_reply_id,
                chunk_count=chunk_index,
                final_text_length=len(final_text),
                status="success",
            )
            _emit_stream_reliability_event(
                "stream_success",
                chat,
                source_message_id,
                stream_reply_id,
            )
            break

        if event.event_type != "chunk":
            continue

        chunks.append(event.text)
        chunk_index += 1
        latest_edit = "".join(chunks)
        if not first_chunk_latency_logged:
            first_chunk_latency_seconds = time.perf_counter() - stream_start_time
            _emit_structured_log(
                "stream_first_chunk_latency",
                channel=chat,
                source_message_id=source_message_id,
                stream_reply_id=stream_reply_id,
                latency_seconds=f"{first_chunk_latency_seconds:.6f}",
            )
            first_chunk_latency_logged = True
        _emit_structured_log(
            "stream_chunk",
            channel=chat,
            source_message_id=source_message_id,
            stream_reply_id=stream_reply_id,
            chunk_index=chunk_index,
            chunk_length=len(event.text),
            total_length=len(latest_edit),
            status="received",
        )
        if stream_reply_id is not None and stream_edit_error is None:
            stream_edit_error = await _edit_stream_reply_with_retries(
                client,
                chat,
                stream_reply_id,
                latest_edit,
                min_interval_seconds,
                max_retries,
                backoff_seconds,
                source_message_id=source_message_id,
            )
            if stream_edit_error is None and not first_visible_update_logged:
                first_visible_update_latency_seconds = (
                    time.perf_counter() - first_visible_update_reference_time
                )
                within_target = (
                    first_visible_update_latency_seconds
                    <= FIRST_VISIBLE_UPDATE_TARGET_SECONDS
                )
                _emit_structured_log(
                    "stream_first_visible_update_latency",
                    channel=chat,
                    source_message_id=source_message_id,
                    stream_reply_id=stream_reply_id,
                    latency_seconds=f"{first_visible_update_latency_seconds:.6f}",
                    latency_target_seconds=f"{FIRST_VISIBLE_UPDATE_TARGET_SECONDS:.6f}",
                    within_target=within_target,
                )
                if not within_target:
                    _emit_structured_log(
                        "stream_first_visible_update_delayed",
                        channel=chat,
                        source_message_id=source_message_id,
                        stream_reply_id=stream_reply_id,
                        latency_seconds=f"{first_visible_update_latency_seconds:.6f}",
                        latency_target_seconds=f"{FIRST_VISIBLE_UPDATE_TARGET_SECONDS:.6f}",
                        recovery_path="typing_indicator_continues_or_fallback",
                    )
                first_visible_update_logged = True
            if stream_edit_error is not None:
                click.echo(stream_edit_error, err=True)

    if not completion_seen:
        _emit_structured_log(
            "stream_end",
            channel=chat,
            source_message_id=source_message_id,
            stream_reply_id=stream_reply_id,
            chunk_count=chunk_index,
            final_text_length=len("".join(chunks)),
            status="failure",
            terminal_error_class="ModelStreamError",
            failure_category="unknown",
        )
        _emit_stream_reliability_event(
            "stream_failure",
            chat,
            source_message_id,
            stream_reply_id,
            failure_category="unknown",
        )
        raise ModelStreamError("claude", "Model stream ended without completion.")

    final_response = completion_text if completion_text else "".join(chunks)
    return final_response, latest_edit, stream_edit_error


async def _send_stream_edit_fallback_message(
    client: TelegramClient,
    chat: str | int,
    response: str,
    reply_to_message_id: Any | None,
    stream_reply_message_id: Any | None,
    source_message_id: str | int | None,
    stream_edit_error: str,
) -> None:
    """Send final response as a new message when stream edits fail."""
    failure_category = _normalize_stream_failure_category(stream_edit_error)
    _emit_stream_reliability_event(
        "stream_fallback",
        chat,
        source_message_id,
        stream_reply_message_id,
        failure_category=failure_category,
    )
    _emit_structured_log(
        "stream_edit_fallback_send_start",
        channel=chat,
        source_message_id=source_message_id,
        stream_reply_id=stream_reply_message_id,
        stream_edit_error=stream_edit_error,
        failure_category=failure_category,
        response_length=len(response),
    )
    try:
        await client.send_message(chat, response, reply_to=reply_to_message_id)
        _emit_structured_log(
            "stream_edit_fallback_send_success",
            channel=chat,
            source_message_id=source_message_id,
            stream_reply_id=stream_reply_message_id,
        )
    except Exception as send_exc:
        error_class = type(send_exc).__name__
        reason = str(send_exc).strip() or error_class
        _emit_structured_log(
            "stream_edit_fallback_send_failure",
            channel=chat,
            source_message_id=source_message_id,
            stream_reply_id=stream_reply_message_id,
            terminal_error_class=error_class,
            reason=reason,
            failure_category=_normalize_stream_failure_category(send_exc),
        )
        _emit_stream_reliability_event(
            "stream_failure",
            chat,
            source_message_id,
            stream_reply_message_id,
            failure_category=_normalize_stream_failure_category(send_exc),
        )
        raise


async def _run_claude_and_reply(
    client: TelegramClient,
    chat: str | int,
    event: Any,
    dangerous: bool = False,
) -> None:
    """Run Claude and send the output back to the source chat as a reply."""
    start_time = time.perf_counter()
    update_id, message_id = _event_ids(event)
    reply_to_message_id = getattr(event.message, "id", None)
    outcome = "success"
    stream_reply_id: str | None = None
    stream_reply_message_id: Any | None = None
    channel_scope_key = _get_channel_session_key(chat, event)
    channel_session_key = _get_active_channel_session_key(channel_scope_key)
    source_message_id = getattr(event.message, "id", None)
    stream_edit_error: str | None = None

    claude_input, skip_reason = _extract_claude_input(event)
    if skip_reason is not None:
        outcome = "skipped"
        click.echo(skip_reason)
        _append_transcript_entry(
            chat,
            event,
            "user",
            _transcript_content_for_event(event, claude_input),
            source_message_id,
        )
        try:
            await client.send_message(chat, skip_reason, reply_to=reply_to_message_id)
        except Exception as send_exc:
            outcome = "failure"
            click.echo(
                f"Failed to send attachment-rejection message: {send_exc}",
                err=True,
            )
    elif claude_input is not None:
        _append_channel_turn(
            channel_session_key,
            "user",
            claude_input,
            source_message_id,
        )
        _append_transcript_entry(
            chat,
            event,
            "user",
            _transcript_content_for_event(event, claude_input),
            source_message_id,
        )
        model_request = _conversation_turns_for_claude(channel_session_key)
        response: str | None = None
        latest_edit = ""
        text_for_claude: str | None = model_request
        attempt_errors: list[str] = []
        attachment_path: str | None = None
        cleanup_path: str | None = None
        has_image_attachment = _is_supported_image_media(
            getattr(event.message, "media", None)
        )
        run_with_dangerous_mode = dangerous or (
            has_image_attachment and _is_image_text_request(claude_input)
        )

        try:
            placeholder_send_kwargs: dict[str, Any] = {}
            if reply_to_message_id is not None:
                placeholder_send_kwargs["reply_to"] = reply_to_message_id
            stream_reply = await client.send_message(
                chat,
                CLAUDE_STREAM_PLACEHOLDER,
                **placeholder_send_kwargs,
            )
            stream_reply_message_id = getattr(stream_reply, "id", None)
            if stream_reply_message_id is not None:
                stream_reply_id = str(stream_reply_message_id)
        except Exception as stream_exc:
            click.echo(
                f"Failed to send stream placeholder message: {stream_exc}",
                err=True,
            )

        if has_image_attachment:
            try:
                attachment_path = await _download_media(
                    event,
                    tempfile.mkdtemp(prefix="tg-cli-claude-image-"),
                )
                if attachment_path is None:
                    raise RuntimeError("Download failed: no file was saved.")
                cleanup_path = attachment_path
                click.echo(
                    "downloaded_claude_attachment "
                    f"update_id={update_id} "
                    f"message_id={message_id} "
                    f"attachment_path={attachment_path}"
                )
            except Exception as exc:
                outcome = "failure"
                error_message = f"Failed to download image attachment: {exc}"
                click.echo(error_message, err=True)
                try:
                    await client.send_message(
                        chat,
                        error_message,
                        reply_to=reply_to_message_id,
                    )
                except Exception as send_exc:
                    outcome = "failure"
                    click.echo(
                        f"Failed to send Claude attachment download error: {send_exc}",
                        err=True,
                    )

        if not (has_image_attachment and attachment_path is None):
            typing_stop_event = asyncio.Event()
            typing_task: asyncio.Task[None] | None = None
            try:
                if _get_typing_indicator_enabled():
                    typing_task = asyncio.create_task(
                        _emit_typing_indicator_until_stopped(
                            client,
                            chat,
                            typing_stop_event,
                            _get_typing_indicator_interval_seconds(),
                        )
                    )
                for attempt in range(1, 3):
                    try:
                        if has_image_attachment and not claude_input:
                            text_for_claude = None
                        if attachment_path is not None:
                            response, latest_edit, stream_edit_error = await _stream_claude_response_with_edits(
                                _run_claude_command_stream(
                                    text_for_claude,
                                    channel_session_key,
                                    run_with_dangerous_mode,
                                    attachment_path,
                                ),
                                client,
                                chat,
                                stream_reply_message_id,
                                source_message_id,
                                request_start_time_seconds=start_time,
                            )
                        else:
                            response, latest_edit, stream_edit_error = await _stream_claude_response_with_edits(
                                _run_claude_command_stream(
                                    text_for_claude,
                                    channel_session_key,
                                    run_with_dangerous_mode,
                                ),
                                client,
                                chat,
                                stream_reply_message_id,
                                source_message_id,
                                request_start_time_seconds=start_time,
                            )
                        break
                    except Exception as exc:
                        attempt_errors.append(str(exc))
                        if attempt == 1:
                            continue

                        outcome = "failure"
                        error_message = (
                            "Claude error after retry (2 attempts): "
                            + "; ".join(
                                f"attempt {index} failed: {reason}"
                                for index, reason in enumerate(attempt_errors, start=1)
                            )
                        )
                        _emit_stream_reliability_event(
                            "stream_failure",
                            chat,
                            source_message_id,
                            stream_reply_message_id,
                            failure_category=_normalize_stream_failure_category(error_message),
                        )
                        click.echo(error_message, err=True)
                        try:
                            await client.send_message(
                                chat, error_message, reply_to=reply_to_message_id
                            )
                        except Exception as send_exc:
                            outcome = "failure"
                            click.echo(
                                f"Failed to send Claude error to sender: {send_exc}",
                                err=True,
                            )
            finally:
                if typing_task is not None:
                    typing_stop_event.set()
                    await typing_task
                if cleanup_path is not None:
                    try:
                        Path(cleanup_path).unlink(missing_ok=True)
                        click.echo(
                            "cleanup_claude_attachment "
                            f"update_id={update_id} "
                            f"message_id={message_id} "
                            f"attachment_path={cleanup_path} "
                            "status=success"
                        )
                    except Exception as cleanup_exc:
                        click.echo(
                            "cleanup_claude_attachment "
                            f"update_id={update_id} "
                            f"message_id={message_id} "
                            f"attachment_path={cleanup_path} "
                            f"status=failure error={cleanup_exc}",
                            err=True,
                        )

        if response is not None:
            image_attachment_sent = False
            generated_image_paths = _extract_generated_image_paths(response)
            validated_generated_image_paths: list[str] = []
            for generated_image_path in generated_image_paths:
                resolved_generated_image_path, generated_image_error = (
                    _resolve_generated_image_path(generated_image_path)
                )
                if generated_image_error is None and resolved_generated_image_path is not None:
                    _emit_structured_log(
                        "generated_image_contract_detected",
                        channel=chat,
                        source_message_id=source_message_id,
                        reply_to_message_id=reply_to_message_id,
                        image_path=resolved_generated_image_path,
                    )
                    validated_generated_image_paths.append(resolved_generated_image_path)
                else:
                    _emit_structured_log(
                        "generated_image_contract_detected",
                        channel=chat,
                        source_message_id=source_message_id,
                        reply_to_message_id=reply_to_message_id,
                        image_path=generated_image_path,
                        validation_error=generated_image_error,
                    )
                    _emit_structured_log(
                        "generated_image_send_failure",
                        channel=chat,
                        source_message_id=source_message_id,
                        reply_to_message_id=reply_to_message_id,
                        image_path=generated_image_path,
                        error_class="ValidationError",
                        reason=generated_image_error
                        or "Generated image validation failed before send.",
                    )
                    if generated_image_error is not None:
                        click.echo(generated_image_error, err=True)
                    try:
                        await client.send_message(
                            chat,
                            _generated_image_failure_user_message(generated_image_error),
                            reply_to=reply_to_message_id,
                        )
                    except Exception as notify_exc:
                        click.echo(
                            "Failed to send generated image failure message: "
                            f"{notify_exc}",
                            err=True,
                        )
            for image_group in _chunk_generated_image_paths(validated_generated_image_paths):
                try:
                    file_arg: str | list[str]
                    if len(image_group) == 1:
                        file_arg = image_group[0]
                    else:
                        file_arg = image_group
                    sent_attachment = await client.send_file(
                        chat,
                        file_arg,
                        caption=None,
                        reply_to=reply_to_message_id,
                    )
                    sent_attachment_items: list[Any]
                    if isinstance(sent_attachment, list):
                        sent_attachment_items = sent_attachment
                    else:
                        sent_attachment_items = [sent_attachment]
                    attachment_message_ids = [
                        getattr(item, "id", None) for item in sent_attachment_items
                    ]
                    for index, image_path in enumerate(image_group):
                        attachment_message_id = (
                            attachment_message_ids[index]
                            if index < len(attachment_message_ids)
                            else None
                        )
                        _emit_structured_log(
                            "generated_image_send_success",
                            channel=chat,
                            source_message_id=source_message_id,
                            reply_to_message_id=reply_to_message_id,
                            attachment_message_id=attachment_message_id,
                            image_path=image_path,
                        )
                    image_attachment_sent = True
                except Exception as send_exc:
                    outcome = "failure"
                    reason = str(send_exc).strip() or type(send_exc).__name__
                    for image_path in image_group:
                        _emit_structured_log(
                            "generated_image_send_failure",
                            channel=chat,
                            source_message_id=source_message_id,
                            reply_to_message_id=reply_to_message_id,
                            image_path=image_path,
                            error_class=type(send_exc).__name__,
                            reason=reason,
                        )
                    click.echo(
                        f"Failed to send generated image attachment: {send_exc}",
                        err=True,
                    )
                    try:
                        await client.send_message(
                            chat,
                            _generated_image_failure_user_message(),
                            reply_to=reply_to_message_id,
                        )
                    except Exception as notify_exc:
                        click.echo(
                            "Failed to send generated image failure message: "
                            f"{notify_exc}",
                            err=True,
                        )
            if image_attachment_sent:
                await _remove_stream_placeholder_message(
                    client,
                    chat,
                    stream_reply_message_id,
                )
            if has_image_attachment and _is_vision_model_unavailable(response):
                response = (
                    response
                    + "\n\n"
                    + "Detected image-vision limitation. Try a vision-capable Claude model "
                    "in your config (and restart the listener), then retry this image request."
                )
            click.echo(response)
            _append_channel_turn(
                channel_session_key,
                "assistant",
                response,
                reply_to_message_id,
            )
            _append_transcript_entry(
                chat,
                event,
                "assistant",
                response,
                reply_to_message_id,
            )
            if not image_attachment_sent:
                if stream_reply_message_id is not None and stream_edit_error is not None:
                    try:
                        await _send_stream_edit_fallback_message(
                            client,
                            chat,
                            response,
                            reply_to_message_id,
                            stream_reply_message_id,
                            source_message_id,
                            stream_edit_error,
                        )
                    except Exception as send_exc:
                        outcome = "failure"
                        click.echo(
                            f"Failed to send stream fallback message: {send_exc}",
                            err=True,
                        )
                elif (
                    stream_reply_message_id is not None
                    and response != latest_edit
                ):
                    try:
                        await client.edit_message(chat, stream_reply_message_id, response)
                    except Exception as edit_exc:
                        stream_edit_error = (
                            str(edit_exc).strip() or type(edit_exc).__name__
                        )
                        _emit_structured_log(
                            "stream_edit_terminal_error",
                            attempt="finalize",
                            channel=chat,
                            source_message_id=source_message_id,
                            stream_reply_id=stream_reply_message_id,
                            terminal_error_class=type(edit_exc).__name__,
                            reason=stream_edit_error,
                            failure_category=_normalize_stream_failure_category(edit_exc),
                        )
                        _emit_stream_reliability_event(
                            "stream_failure",
                            chat,
                            source_message_id,
                            stream_reply_message_id,
                            failure_category=_normalize_stream_failure_category(edit_exc),
                        )
                        click.echo(
                            f"Failed to finalize stream reply message: {edit_exc}",
                            err=True,
                        )
                        try:
                            await _send_stream_edit_fallback_message(
                                client,
                                chat,
                                response,
                                reply_to_message_id,
                                stream_reply_message_id,
                                source_message_id,
                                stream_edit_error,
                            )
                        except Exception as send_exc:
                            outcome = "failure"
                            click.echo(
                                f"Failed to send stream fallback message: {send_exc}",
                                err=True,
                            )
                if stream_reply_message_id is None:
                    try:
                        await client.send_message(chat, response, reply_to=reply_to_message_id)
                    except Exception as send_exc:
                        outcome = "failure"
                        click.echo(f"Failed to send Claude response: {send_exc}", err=True)
    else:
        outcome = "skipped"

    elapsed = time.perf_counter() - start_time
    status_line = (
        f"Message {message_id} processed in {elapsed:.3f}s with status: {outcome}."
    )
    configured_timeout = _get_claude_timeout()
    if stream_reply_id is not None:
        status_line += f" stream_reply_id={stream_reply_id}"
    if stream_edit_error is not None:
        status_line += f" stream_edit_error={stream_edit_error}"
    if outcome == "success" and elapsed > configured_timeout:
        status_line += f" Exceeded {configured_timeout}s timeout target."
    click.echo(status_line)


def _format_media_info(message: Any) -> str:
    """Return '[file: <filename> (<size>)]' for media messages."""
    if message.media is None:
        return ""

    doc = getattr(message.media, "document", None)
    if doc is not None:
        filename = "unknown"
        for attr in getattr(doc, "attributes", []):
            fname = getattr(attr, "file_name", None)
            if fname:
                filename = fname
                break
        size = getattr(doc, "size", 0)
        if size >= 1024 * 1024:
            size_str = f"{size / (1024 * 1024):.1f}MB"
        elif size >= 1024:
            size_str = f"{size / 1024:.1f}KB"
        else:
            size_str = f"{size}B"
        return f"[file: {filename} ({size_str})]"

    photo = getattr(message.media, "photo", None)
    if photo is not None:
        sizes = getattr(photo, "sizes", [])
        size = 0
        if sizes:
            size = getattr(sizes[-1], "size", 0)
        if size >= 1024 * 1024:
            size_str = f"{size / (1024 * 1024):.1f}MB"
        elif size >= 1024:
            size_str = f"{size / 1024:.1f}KB"
        else:
            size_str = f"{size}B"
        return f"[file: photo.jpg ({size_str})]"

    return "[file: unknown]"


def _format_message(event: Any) -> str:
    """Format a message as '[YYYY-MM-DD HH:MM:SS] <sender>: <text>'."""
    dt = event.message.date
    if dt is not None:
        ts = dt.strftime("%Y-%m-%d %H:%M:%S")
    else:
        ts = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    sender = event.message.sender_id or "unknown"
    sender_name = str(sender)
    if event.message.sender:
        s = event.message.sender
        first = getattr(s, "first_name", None) or ""
        last = getattr(s, "last_name", None) or ""
        name = f"{first} {last}".strip()
        if name:
            sender_name = name

    text = event.message.text or ""
    if event.message.media is not None:
        media_info = _format_media_info(event.message)
        if text:
            text = f"{text} {media_info}"
        else:
            text = media_info

    return f"[{ts}] <{sender_name}>: {text}"


def _format_auto_reply(template: str, event: Any) -> str:
    """Render an auto-reply template with simple event placeholders."""
    sender = event.message.sender_id or "unknown"
    sender_name = str(sender)
    if event.message.sender:
        s = event.message.sender
        first = getattr(s, "first_name", None) or ""
        last = getattr(s, "last_name", None) or ""
        name = f"{first} {last}".strip()
        if name:
            sender_name = name

    return (
        template.replace("{sender_id}", str(sender))
        .replace("{sender_name}", sender_name)
        .replace("{message}", str(event.message.text or ""))
        .replace("{message_id}", str(event.message.id))
        .replace("{chat_id}", str(getattr(event.message, "chat_id", "")))
    )


def _message_to_dict(event: Any) -> dict[str, object]:
    """Convert a message event to a JSON-serializable dict."""
    dt = event.message.date
    if dt is not None:
        ts = dt.isoformat()
    else:
        ts = datetime.now(tz=timezone.utc).isoformat()

    sender_name = str(event.message.sender_id or "unknown")
    if event.message.sender:
        s = event.message.sender
        first = getattr(s, "first_name", None) or ""
        last = getattr(s, "last_name", None) or ""
        name = f"{first} {last}".strip()
        if name:
            sender_name = name

    result: dict[str, object] = {
        "timestamp": ts,
        "sender_id": event.message.sender_id,
        "sender_name": sender_name,
        "message_id": event.message.id,
        "text": event.message.text or "",
        "has_media": event.message.media is not None,
    }

    if event.message.media is not None:
        doc = getattr(event.message.media, "document", None)
        if doc is not None:
            filename = "unknown"
            for attr in getattr(doc, "attributes", []):
                fname = getattr(attr, "file_name", None)
                if fname:
                    filename = fname
                    break
            result["attachment"] = {
                "filename": filename,
                "size": getattr(doc, "size", 0),
            }
        else:
            photo = getattr(event.message.media, "photo", None)
            if photo is not None:
                sizes = getattr(photo, "sizes", [])
                size = 0
                if sizes:
                    size = getattr(sizes[-1], "size", 0)
                result["attachment"] = {
                    "filename": "photo.jpg",
                    "size": size,
                }

    return result


async def _download_media(event: Any, download_dir: str) -> Optional[str]:
    """Download media from an event message if present. Returns saved path or None."""
    if event.message.media is None:
        return None

    os.makedirs(download_dir, exist_ok=True)

    file_size = 0
    doc = getattr(event.message.media, "document", None)
    if doc is not None:
        file_size = getattr(doc, "size", 0)
    else:
        photo = getattr(event.message.media, "photo", None)
        if photo is not None:
            sizes = getattr(photo, "sizes", [])
            if sizes:
                file_size = getattr(sizes[-1], "size", 0)

    show_progress = file_size > PROGRESS_THRESHOLD

    progress_bar: Any = None
    if show_progress:
        progress_bar = click.progressbar(
            length=file_size,
            label="Downloading",
            width=40,
        )

    last_sent = 0

    def _progress_callback(received: int, total: int) -> None:
        nonlocal last_sent
        if progress_bar is not None:
            delta = received - last_sent
            if delta > 0:
                progress_bar.update(delta)
            last_sent = received

    try:
        if progress_bar is not None:
            progress_bar.__enter__()

        path = await event.message.download_media(
            file=download_dir,
            progress_callback=_progress_callback if show_progress else None,
        )
    finally:
        if progress_bar is not None:
            progress_bar.__exit__(None, None, None)

    return str(path) if path is not None else None


def _parse_allowed_sender_ids(raw_value: str | None) -> set[int]:
    """Parse comma-separated sender ids into a normalized set of ints."""
    if raw_value is None:
        return set()

    normalized = raw_value.strip()
    if not normalized:
        return set()

    parsed: set[int] = set()
    for token in normalized.split(","):
        sender_token = token.strip()
        if not sender_token:
            continue
        try:
            parsed.add(int(sender_token))
        except ValueError as exc:
            raise click.ClickException(
                "allowed_sender_ids must be a comma-separated list of numeric sender IDs."
            ) from exc
    return parsed


def _resolve_allowed_sender_ids(cli_ids: tuple[int, ...]) -> set[int]:
    """Resolve sender allowlist IDs by precedence: CLI > env/config."""
    if cli_ids:
        return set(cli_ids)

    configured_ids = resolve_config_value("allowed_sender_ids")
    return _parse_allowed_sender_ids(configured_ids)


def _resolve_event_chat_target(chat: str | int, event: Any) -> str | int:
    """Resolve the per-event chat target for reply/send operations."""
    message_chat_id = getattr(event.message, "chat_id", None)
    if isinstance(message_chat_id, int):
        return message_chat_id
    if isinstance(message_chat_id, str) and message_chat_id:
        return message_chat_id
    return chat


def _resolve_sender_id_for_allowlist(event: Any) -> int | None:
    """Resolve sender identity for allowlist checks across chat modes."""
    sender_id = getattr(event.message, "sender_id", None)
    if isinstance(sender_id, int):
        return sender_id

    # Channel posts can omit sender_id; allowlisting the channel ID should still work.
    is_channel_post = getattr(event.message, "post", False) is True
    if is_channel_post:
        channel_id = getattr(event.message, "chat_id", None)
        if isinstance(channel_id, int):
            return channel_id

    return None


def _is_sender_allowed(event: Any, allowed_sender_ids: set[int]) -> bool:
    """Return true when an event passes sender allowlist checks."""
    if not allowed_sender_ids:
        return True

    if bool(getattr(event.message, "out", False)):
        return True

    sender_id = _resolve_sender_id_for_allowlist(event)
    return sender_id is not None and sender_id in allowed_sender_ids


def _parse_session_control_command(
    message_text: str | None,
) -> tuple[SessionControlCommand | None, str | None]:
    """Parse supported chat session commands from incoming text."""
    if message_text is None:
        return None, None

    stripped = message_text.strip()
    if not stripped.startswith("/"):
        return None, None

    parts = stripped.split()
    command = parts[0].lower()
    args = parts[1:]

    if command == "/new":
        if args:
            return None, f"Malformed /new command. {SESSION_COMMAND_USAGE}"
        return {"action": "new", "name": None}, None

    if command == "/reset":
        if args:
            return None, f"Malformed /reset command. {SESSION_COMMAND_USAGE}"
        return {"action": "reset", "name": None}, None

    if command == "/list-sessions":
        if args:
            return None, f"Malformed /list-sessions command. {SESSION_COMMAND_USAGE}"
        return {"action": "list-sessions", "name": None}, None

    if command == "/session":
        if len(args) != 1:
            return None, f"Malformed /session command. {SESSION_COMMAND_USAGE}"
        session_name = args[0].strip()
        if not session_name:
            return None, f"Malformed /session command. {SESSION_COMMAND_USAGE}"
        name_error = _validate_session_name(session_name)
        if name_error is not None:
            return None, f"{name_error} {SESSION_COMMAND_USAGE}"
        return {"action": "session", "name": session_name}, None

    if command.startswith(("/new", "/reset", "/session", "/list-sessions")):
        return None, SESSION_COMMAND_UNKNOWN_MESSAGE

    return None, None


async def _handle_session_control_command(
    client: TelegramClient,
    chat: str | int,
    event: Any,
) -> bool:
    """Handle session control commands before normal Claude processing."""
    command, parse_error = _parse_session_control_command(getattr(event.message, "text", None))
    if command is None and parse_error is None:
        return False

    reply_to_message_id = getattr(event.message, "id", None)
    if parse_error is not None:
        await client.send_message(chat, parse_error, reply_to=reply_to_message_id)
        return True

    if command is None:
        return False

    action = command["action"]
    name = command["name"]
    if action == "new":
        scope_key = _get_channel_session_key(chat, event)
        active_session_name = _create_new_scope_session(scope_key)
        await client.send_message(
            chat,
            f"Created and activated new session: {active_session_name}",
            reply_to=reply_to_message_id,
        )
        return True

    if action == "session" and name is not None:
        scope_key = _get_channel_session_key(chat, event)
        was_existing = name in _scope_session_names(scope_key)
        active_session_name = _activate_scope_session(scope_key, name)
        response_text = (
            f"Switched to session: {active_session_name}"
            if was_existing
            else f"Created and activated session: {active_session_name}"
        )
        await client.send_message(
            chat,
            response_text,
            reply_to=reply_to_message_id,
        )
        return True

    if action == "list-sessions":
        scope_key = _get_channel_session_key(chat, event)
        await client.send_message(
            chat,
            _format_scope_session_list(scope_key),
            reply_to=reply_to_message_id,
        )
        return True

    if action == "reset":
        scope_key = _get_channel_session_key(chat, event)
        _reset_scope_sessions(scope_key)
        await client.send_message(
            chat,
            SESSION_RESET_SUCCESS_MESSAGE,
            reply_to=reply_to_message_id,
        )
        return True

    details = action if name is None else f"{action}:{name}"
    await client.send_message(
        chat,
        f"{SESSION_COMMAND_NOT_IMPLEMENTED_MESSAGE}\nrequested={details}",
        reply_to=reply_to_message_id,
    )
    return True


async def _listen(
    client: TelegramClient,
    chat: str | int,
    as_json: bool,
    timeout: Optional[int],
    once: bool,
    download_dir: Optional[str] = None,
    auto_reply: Optional[str] = None,
    dangerous: bool = False,
    allowed_sender_ids: set[int] | None = None,
) -> None:
    """Run the listener loop."""
    stop_event = asyncio.Event()
    self_id: Optional[int] = None
    effective_allowed_sender_ids = allowed_sender_ids or set()

    loop = asyncio.get_running_loop()

    def _signal_handler() -> None:
        stop_event.set()

    loop.add_signal_handler(signal.SIGINT, _signal_handler)
    loop.add_signal_handler(signal.SIGTERM, _signal_handler)

    async with client:
        if auto_reply is not None:
            me = await client.get_me()
            self_id = getattr(me, "id", None)

        entity = await client.get_entity(chat)

        @client.on(events.NewMessage(chats=[entity]))  # type: ignore[misc, unused-ignore, untyped-decorator]
        async def handler(event: Any) -> None:
            target_chat = _resolve_event_chat_target(chat, event)
            sender_id = _resolve_sender_id_for_allowlist(event)
            if not _is_sender_allowed(event, effective_allowed_sender_ids):
                _emit_structured_log(
                    "sender_rejected",
                    channel=target_chat,
                    sender_id=sender_id,
                    message_id=getattr(event.message, "id", "unknown"),
                )
                return

            if as_json:
                click.echo(json.dumps(_message_to_dict(event)))
            else:
                click.echo(_format_message(event))
            if download_dir is not None:
                saved = await _download_media(event, download_dir)
                if saved is not None:
                    click.echo(f"  -> Downloaded: {saved}")

            if await _handle_session_control_command(client, target_chat, event):
                if once:
                    stop_event.set()
                return

            await _run_claude_and_reply(client, target_chat, event, dangerous)

            if auto_reply is not None:
                is_out = bool(getattr(event.message, "out", False))
                if not is_out and (self_id is None or sender_id != self_id):
                    reply_text = _format_auto_reply(auto_reply, event)
                    try:
                        await client.send_message(
                            target_chat,
                            reply_text,
                            reply_to=event.message.id,
                        )
                    except Exception as e:
                        click.echo(f"Auto-reply failed: {e}", err=True)
            if once:
                stop_event.set()

        while not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=float(timeout) if timeout is not None else None,
                )
            except asyncio.TimeoutError:
                break


@click.command("listen")
@click.option("--chat", default=None, help="Chat username (@user) or numeric ID.")
@click.option(
    "--allowed-sender-id",
    "allowed_sender_ids",
    multiple=True,
    type=int,
    help=(
        "Allow processing only for these sender IDs in the target chat. "
        "Repeat the option for multiple IDs."
    ),
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Output messages as JSON lines.")
@click.option("--timeout", default=None, type=int, help="Auto-exit after N seconds of no new messages.")
@click.option("--once", is_flag=True, default=False, help="Wait for a single message, print it, and exit.")
@click.option(
    "--auto-reply",
    default=None,
    help=(
        "Automatically reply to each incoming message. "
        "Use {sender_name}, {sender_id}, {message}, {message_id}, {chat_id} placeholders."
    ),
)
@click.option(
    "--download-dir",
    default=None,
    type=click.Path(),
    help="Auto-download incoming files to this directory.",
)
@click.option(
    "--dangerous",
    is_flag=True,
    default=True,
    help=(
        "Run Claude with --dangerously-bypass-approvals-and-sandbox for incoming messages "
        "(default: enabled)."
    ),
)
def listen(
    chat: str | None,
    allowed_sender_ids: tuple[int, ...],
    as_json: bool,
    timeout: int | None,
    once: bool,
    auto_reply: str | None,
    download_dir: str | None,
    dangerous: bool,
) -> None:
    """Listen for incoming messages in a Telegram chat."""
    ensure_missing_required_config()

    # Resolve chat
    chat = resolve_config_value("default_chat", cli_value=chat)
    if not chat:
        click.echo("Error: --chat is required (or set default_chat in config).", err=True)
        sys.exit(1)

    # Resolve chat ID if numeric
    resolved_chat: str | int = chat
    try:
        resolved_chat = int(chat)
    except ValueError:
        pass

    try:
        resolved_allowed_sender_ids = _resolve_allowed_sender_ids(allowed_sender_ids)
    except click.ClickException as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)

    try:
        client = get_client()
    except AuthenticationError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)

    click.echo(f"Listener started for {resolved_chat} (status: active). Press Ctrl+C to stop.")
    if resolved_allowed_sender_ids:
        allowed_list = ", ".join(str(sender_id) for sender_id in sorted(resolved_allowed_sender_ids))
        click.echo(f"Sender allowlist enabled: {allowed_list}")
    else:
        click.echo("Sender allowlist disabled: processing all senders in configured chat.")

    try:
        asyncio.run(
            _listen(
                client,
                resolved_chat,
                as_json,
                timeout,
                once,
                download_dir,
                auto_reply,
                dangerous,
                resolved_allowed_sender_ids,
            )
        )
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)
