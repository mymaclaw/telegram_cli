"""Configuration file management for tg-cli."""

import os
import sys
from pathlib import Path
from typing import Any, Optional

import tomli_w
import click

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

CONFIG_DIR = Path.home() / ".tg-cli"
CONFIG_FILE = CONFIG_DIR / "config.toml"

CONFIG_KEYS = [
    "api_id",
    "api_hash",
    "bot_token",
    "default_chat",
    "allowed_sender_ids",
    "message_format",
    "download_dir",
    "claude_timeout_seconds",
    "conversation_turn_window",
    "stream_edit_min_interval_seconds",
    "stream_edit_retry_attempts",
    "stream_edit_retry_backoff_seconds",
    "typing_indicator_enabled",
    "typing_indicator_interval_seconds",
]
REQUIRED_CONFIG_SCHEMA: dict[str, str] = {
    "api_id": "",
    "api_hash": "",
    "default_chat": "",
    "claude_timeout_seconds": "1200",
}

SETUP_HINTS: dict[str, dict[str, object]] = {
    "api_id": {
        "steps": [
            "Open https://my.telegram.org and open API development tools.",
            "Create a new app and copy the shown API ID value.",
        ],
        "example": "1234567",
    },
    "api_hash": {
        "steps": [
            "Open https://my.telegram.org and go to API development tools.",
            "Use the App page to copy your API hash string.",
        ],
        "example": "0123abcdef0123abcdef0123abcdef01",
    },
    "bot_token": {
        "steps": [
            "Open @BotFather in Telegram and create/select your bot.",
            "Use /token to retrieve the bot token for that bot.",
        ],
        "example": "1234567890:AAExampleBotTokenValue",
    },
    "default_chat": {
        "steps": [
            "Open the Telegram app and create the target chat to receive bot replies.",
            "Use the chat handle (for usernames) or chat id (for channels/groups) as the value.",
        ],
        "example": "@support_channel or 1234567890",
    },
    "claude_timeout_seconds": {
        "steps": [
            "Choose the maximum time to wait for each model turn before aborting.",
            "Set a whole-number seconds value that leaves enough time for long responses.",
        ],
        "example": "1200",
    },
}
DEFAULT_CONFIG: dict[str, Any] = {
    "api_id": "",
    "api_hash": "",
    "bot_token": "",
    "default_chat": "",
    "allowed_sender_ids": "",
    "message_format": "text",
    "download_dir": ".",
    "claude_timeout_seconds": "1200",
    "conversation_turn_window": "10",
    "stream_edit_min_interval_seconds": "0",
    "stream_edit_retry_attempts": "2",
    "stream_edit_retry_backoff_seconds": "0.5",
    "typing_indicator_enabled": "true",
    "typing_indicator_interval_seconds": "4",
}

ENV_MAP: dict[str, str] = {
    "api_id": "TG_CLI_API_ID",
    "api_hash": "TG_CLI_API_HASH",
    "bot_token": "TG_CLI_BOT_TOKEN",
    "default_chat": "TG_CLI_CHAT",
    "allowed_sender_ids": "TG_CLI_ALLOWED_SENDER_IDS",
    "message_format": "TG_CLI_FORMAT",
    "download_dir": "TG_CLI_DOWNLOAD_DIR",
    "claude_timeout_seconds": "TG_CLI_CLAUDE_TIMEOUT_SECONDS",
    "conversation_turn_window": "TG_CLI_CONVERSATION_TURN_WINDOW",
    "stream_edit_min_interval_seconds": "TG_CLI_STREAM_EDIT_MIN_INTERVAL_SECONDS",
    "stream_edit_retry_attempts": "TG_CLI_STREAM_EDIT_RETRY_ATTEMPTS",
    "stream_edit_retry_backoff_seconds": "TG_CLI_STREAM_EDIT_RETRY_BACKOFF_SECONDS",
    "typing_indicator_enabled": "TG_CLI_TYPING_INDICATOR_ENABLED",
    "typing_indicator_interval_seconds": "TG_CLI_TYPING_INDICATOR_INTERVAL_SECONDS",
}


def _normalize_config_value(value: Any) -> Optional[str]:
    """Normalize config values to strings and treat blank values as unset."""
    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized:
        return None
    return normalized


def _log_value_for_output(value: Any) -> str:
    """Return a compact string representation for structured logging."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _emit_setup_log(event: str, **fields: Any) -> None:
    """Emit a structured setup-related log line."""
    parts = [event]
    for key, value in fields.items():
        parts.append(f"{key}={_log_value_for_output(value)}")
    click.echo(" ".join(parts))


def load_config() -> dict[str, Any]:
    """Read config.toml and return merged dict including defaults."""
    if not CONFIG_FILE.exists():
        save_config(DEFAULT_CONFIG)
        return dict(DEFAULT_CONFIG)

    with open(CONFIG_FILE, "rb") as f:
        data = dict(tomllib.load(f))

    merged = dict(DEFAULT_CONFIG)
    merged.update(data)

    if merged != data:
        # Keep defaults persisted on disk if missing keys were added.
        save_config(merged)

    return merged


def save_config(data: dict[str, Any]) -> None:
    """Write dict to config.toml, creating ~/.tg-cli/ if needed."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "wb") as f:
        tomli_w.dump(data, f)

    if os.name != "nt":
        CONFIG_FILE.chmod(0o600)


def get_config_value(key: str) -> Optional[str]:
    """Get a config value using the shared precedence resolver."""
    return resolve_config_value(key)


def resolve_config_value(key: str, *, cli_value: Any | None = None) -> Optional[str]:
    """Resolve a config value by precedence: CLI > env > file > default."""
    cli_normalized = _normalize_config_value(cli_value)
    if cli_normalized is not None:
        return cli_normalized

    env_var = ENV_MAP.get(key)
    if env_var:
        env_val = os.environ.get(env_var)
        env_normalized = _normalize_config_value(env_val)
        if env_normalized is not None:
            return env_normalized

    config = load_config()
    file_normalized = _normalize_config_value(config.get(key))
    if file_normalized is not None:
        return file_normalized

    return _normalize_config_value(DEFAULT_CONFIG.get(key))


def get_missing_required_config_keys() -> list[str]:
    """Return required config keys that are currently missing or blank."""
    return [key for key in REQUIRED_CONFIG_SCHEMA if get_config_value(key) is None]


def ensure_missing_required_config() -> None:
    """Prompt for missing required config values and persist them locally.

    Interactive prompts are only available when stdin is a TTY. When non-interactive,
    fail early with a clear missing-key message.
    """
    missing_keys = get_missing_required_config_keys()
    if not missing_keys:
        return

    _emit_setup_log(
        "setup_prompt_start",
        required_keys=",".join(missing_keys),
        total=len(missing_keys),
    )

    if not sys.stdin.isatty():
        message = f"Missing required config keys: {', '.join(missing_keys)}"
        _emit_setup_log("setup_prompt_end", status="blocked", reason="non-interactive")
        click.echo(message, err=True)
        raise SystemExit(1)

    config = load_config()
    for key in missing_keys:
        _emit_setup_log("setup_prompt_key_start", key=key)
        while True:
            value = click.prompt(f"Missing required config for '{key}'")
            if value == "?":
                click.echo(render_config_setup_hint(key))
                _emit_setup_log(
                    "setup_prompt_key_hint",
                    key=key,
                    action="show_hint",
                )
                continue

            normalized = _normalize_config_value(value)
            if normalized is None:
                _emit_setup_log(
                    "setup_prompt_key_invalid",
                    key=key,
                    reason="empty",
                )
                click.echo(f"Config value for '{key}' cannot be empty.")
                continue

            config[key] = normalized
            _emit_setup_log(
                "setup_prompt_key_end",
                key=key,
                status="set",
            )
            break

    _emit_setup_log("setup_prompt_end", status="complete", total=len(missing_keys))

    save_config(config)


def render_config_setup_hint(key: str) -> str:
    """Render deterministic setup guidance text for a required config key."""
    hint = SETUP_HINTS.get(key)
    if hint is None:
        return f"No setup hints configured for key '{key}'."

    steps = hint.get("steps")
    example_value = hint.get("example")
    if not isinstance(steps, list) or not isinstance(example_value, str):
        raise TypeError(f"Invalid setup hint definition for key '{key}'.")

    lines = [f"Setup help for '{key}':"]
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, str):
            raise TypeError(f"Invalid setup hint step for key '{key}'.")
        lines.append(f"{index}. {step}")

    lines.append(f"Example value: {example_value}")
    return "\n".join(lines)
