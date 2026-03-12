"""Agent profile setup and tmux listener orchestration commands."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import Any, cast

import click
import tomli_w

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from tg_cli.config import DEFAULT_CONFIG


AGENT_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _agent_home_path(home_base: str, name: str) -> Path:
    """Resolve the profile HOME path for an agent name."""
    return Path(home_base).expanduser() / name


def _agent_config_path(agent_home: Path) -> Path:
    """Return the agent config file path."""
    return agent_home / ".tg-cli" / "config.toml"


def _load_agent_config(config_path: Path) -> dict[str, Any]:
    """Load agent config and merge with defaults."""
    merged = dict(DEFAULT_CONFIG)
    if not config_path.exists():
        return merged

    with open(config_path, "rb") as handle:
        data = dict(tomllib.load(handle))
    merged.update(data)
    return merged


def _save_agent_config(config_path: Path, data: dict[str, Any]) -> None:
    """Persist an agent config with secure file permissions."""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    with open(config_path, "wb") as handle:
        tomli_w.dump(data, handle)

    if os.name != "nt":
        config_path.chmod(0o600)


def _prompt_optional(label: str, current_value: str | None = None) -> str:
    """Prompt for an optional value with a default current value."""
    prompt_default = current_value or ""
    return cast(
        str,
        click.prompt(
            label,
            default=prompt_default,
            show_default=bool(prompt_default),
        ),
    )


def _set_if_nonempty(data: dict[str, Any], key: str, value: str | None) -> None:
    """Set a config key only when value is non-empty after trim."""
    if value is None:
        return
    normalized = value.strip()
    if normalized:
        data[key] = normalized


def _resolve_effective_chat(data: dict[str, Any], cli_chat: str | None) -> str | None:
    """Resolve a chat value from CLI override or saved config."""
    if cli_chat is not None and cli_chat.strip():
        return cli_chat.strip()
    raw = str(data.get("default_chat", "")).strip()
    if raw:
        return raw
    return None


def _build_tmux_session_name(prefix: str, name: str) -> str:
    """Build deterministic tmux session name for agent listener."""
    return f"{prefix}-{name}"


@click.group("agents")
def agents() -> None:
    """Manage isolated multi-agent profiles and listener sessions."""


@agents.command("configure")
@click.option("--name", default=None, help="Agent profile name, e.g. planner.")
@click.option(
    "--home-base",
    default="~/.tg-agents",
    show_default=True,
    help="Base directory containing per-agent HOME folders.",
)
@click.option("--api-id", default=None, help="Telegram API ID.")
@click.option("--api-hash", default=None, help="Telegram API hash.")
@click.option("--bot-token", default=None, help="BotFather token for bot auth mode.")
@click.option("--default-chat", default=None, help="Default destination chat/channel.")
@click.option(
    "--allowed-sender-ids",
    default=None,
    help="Comma-separated sender IDs allowed to trigger listener actions.",
)
@click.option(
    "--owner-id",
    type=int,
    default=None,
    help="Single owner sender ID shortcut (sets allowed_sender_ids if omitted).",
)
@click.option(
    "--interactive/--no-interactive",
    default=True,
    show_default=True,
    help="Prompt for any missing values during setup.",
)
@click.option(
    "--authenticate/--no-authenticate",
    default=False,
    show_default=True,
    help="Run tg-cli auth inside agent HOME after writing config.",
)
@click.option(
    "--cli-bin",
    default="tg-cli",
    show_default=True,
    help="CLI binary to invoke for optional auth step.",
)
def configure_agent(
    name: str | None,
    home_base: str,
    api_id: str | None,
    api_hash: str | None,
    bot_token: str | None,
    default_chat: str | None,
    allowed_sender_ids: str | None,
    owner_id: int | None,
    interactive: bool,
    authenticate: bool,
    cli_bin: str,
) -> None:
    """Configure one agent profile with optional interactive prompts.

    Run without flags to get an interactive setup wizard that asks for
    all required values (agent name, API ID, API hash, bot token, etc.).
    """
    # Track whether name was provided via CLI flag
    cli_name_was_none = name is None

    # Prompt for agent name if not provided
    if name is None:
        if not interactive:
            raise click.ClickException("--name is required in non-interactive mode.")
        while True:
            name = cast(
                str, click.prompt("Agent name (e.g. coder, planner, researcher)")
            )
            if AGENT_NAME_PATTERN.match(name) is not None:
                break
            click.echo(
                "Invalid name. Use lowercase letters, numbers, hyphens, "
                "or underscores (e.g. coder, my-bot, agent2)."
            )
    elif AGENT_NAME_PATTERN.match(name) is None:
        raise click.ClickException("Invalid --name. Use pattern ^[a-z0-9][a-z0-9_-]*$.")

    agent_home = _agent_home_path(home_base, name)
    config_path = _agent_config_path(agent_home)
    data = _load_agent_config(config_path)

    _set_if_nonempty(data, "api_id", api_id)
    _set_if_nonempty(data, "api_hash", api_hash)
    _set_if_nonempty(data, "bot_token", bot_token)
    _set_if_nonempty(data, "default_chat", default_chat)
    _set_if_nonempty(data, "allowed_sender_ids", allowed_sender_ids)

    if owner_id is not None and not str(data.get("allowed_sender_ids", "")).strip():
        data["allowed_sender_ids"] = str(owner_id)

    if interactive:
        click.echo("")
        click.echo(f"Configuring agent '{name}'...")
        click.echo("")

        click.echo("1) Go to https://my.telegram.org -> API development tools")
        click.echo("   Create an app to get your API ID and API Hash.")
        current_api_id = str(data.get("api_id", "")).strip()
        data["api_id"] = _prompt_optional(
            "Telegram API ID", current_api_id or None
        )

        current_api_hash = str(data.get("api_hash", "")).strip()
        data["api_hash"] = _prompt_optional(
            "Telegram API Hash", current_api_hash or None
        )

        click.echo("")
        click.echo("2) Open @BotFather in Telegram -> /newbot or /token")
        click.echo("   to create a bot and get its token.")
        current_bot_token = str(data.get("bot_token", "")).strip()
        data["bot_token"] = _prompt_optional(
            "Bot token (e.g. 123456:ABC-DEF...)", current_bot_token or None
        )

        click.echo("")
        click.echo("3) Your Telegram user/chat ID where the bot will send messages.")
        click.echo("   Send /start to @userinfobot to find your user ID.")
        current_chat = str(data.get("default_chat", "")).strip()
        data["default_chat"] = _prompt_optional(
            "Default chat ID", current_chat or None,
        )

        click.echo("")
        click.echo("4) Sender IDs allowed to interact with the bot (usually your own user ID).")
        current_allowed = str(data.get("allowed_sender_ids", "")).strip()
        if not current_allowed:
            # Default to the chat ID since it's usually the owner
            current_allowed = str(data.get("default_chat", "")).strip()
        data["allowed_sender_ids"] = _prompt_optional(
            "Allowed sender IDs (comma-separated)",
            current_allowed or None,
        )

    _save_agent_config(config_path, data)

    click.echo("")
    click.echo(f"Agent configured: {name}")
    click.echo(f"Agent HOME: {agent_home}")
    click.echo(f"Config file: {config_path}")

    if authenticate:
        _run_agent_auth(data, agent_home, cli_bin)

    # In interactive mode without --name, offer to configure more agents
    if interactive and cli_name_was_none:
        # Reuse the shared API credentials for subsequent agents
        shared_api_id = str(data.get("api_id", "")).strip()
        shared_api_hash = str(data.get("api_hash", "")).strip()
        shared_chat = str(data.get("default_chat", "")).strip()
        shared_allowed = str(data.get("allowed_sender_ids", "")).strip()

        while click.confirm("\nConfigure another agent?", default=False):
            while True:
                next_name = cast(
                    str,
                    click.prompt("Agent name (e.g. coder, planner, researcher)"),
                )
                if AGENT_NAME_PATTERN.match(next_name) is not None:
                    break
                click.echo(
                    "Invalid name. Use lowercase letters, numbers, hyphens, "
                    "or underscores (e.g. coder, my-bot, agent2)."
                )

            next_home = _agent_home_path(home_base, next_name)
            next_config_path = _agent_config_path(next_home)
            next_data = _load_agent_config(next_config_path)

            # Pre-fill shared values
            next_data["api_id"] = shared_api_id
            next_data["api_hash"] = shared_api_hash
            next_data["default_chat"] = shared_chat
            next_data["allowed_sender_ids"] = shared_allowed

            click.echo("")
            click.echo(f"Configuring agent '{next_name}'...")
            click.echo(f"(API ID and API Hash carried over from '{name}')")
            click.echo("")
            click.echo("This agent needs its own bot token from @BotFather.")
            next_bot_token = _prompt_optional(
                "Bot token (from @BotFather)",
                str(next_data.get("bot_token", "")).strip() or None,
            )
            next_data["bot_token"] = next_bot_token

            next_chat = _prompt_optional(
                "Default chat ID", shared_chat or None
            )
            next_data["default_chat"] = next_chat

            next_allowed = _prompt_optional(
                "Allowed sender IDs",
                shared_allowed or next_chat or None,
            )
            next_data["allowed_sender_ids"] = next_allowed

            _save_agent_config(next_config_path, next_data)
            click.echo("")
            click.echo(f"Agent configured: {next_name}")
            click.echo(f"Agent HOME: {next_home}")
            click.echo(f"Config file: {next_config_path}")

            if authenticate:
                _run_agent_auth(next_data, next_home, cli_bin)


def _run_agent_auth(
    data: dict[str, Any], agent_home: Path, cli_bin: str
) -> None:
    """Run tg-cli auth inside agent HOME."""
    auth_cmd = [cli_bin, "auth"]
    effective_bot_token = str(data.get("bot_token", "")).strip()
    if effective_bot_token:
        auth_cmd.extend(["--bot-token", effective_bot_token])

    env = dict(os.environ)
    env["HOME"] = str(agent_home)
    import site
    real_user_site = site.getusersitepackages()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{real_user_site}:{existing}" if existing else real_user_site
    subprocess.run(auth_cmd, env=env, check=True)
    click.echo("Authentication completed for agent profile.")


@agents.command("listen-tmux")
@click.option(
    "--name",
    "names",
    multiple=True,
    required=True,
    help="Agent profile name (repeatable).",
)
@click.option(
    "--home-base",
    default="~/.tg-agents",
    show_default=True,
    help="Base directory containing per-agent HOME folders.",
)
@click.option(
    "--chat",
    default=None,
    help="Override chat target for all launched listeners.",
)
@click.option(
    "--allowed-sender-id",
    "allowed_sender_ids",
    type=int,
    multiple=True,
    help="Allowed sender ID (repeatable).",
)
@click.option(
    "--owner-id",
    type=int,
    default=None,
    help="Single owner ID shortcut when no --allowed-sender-id values are supplied.",
)
@click.option(
    "--session-prefix",
    default="tg-agent",
    show_default=True,
    help="Prefix for tmux session names.",
)
@click.option(
    "--cli-bin",
    default="tg-cli",
    show_default=True,
    help="CLI binary to run inside tmux sessions.",
)
@click.option(
    "--restart/--no-restart",
    default=True,
    show_default=True,
    help="Restart tmux session if it already exists.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Print tmux commands without launching sessions.",
)
def listen_tmux(
    names: tuple[str, ...],
    home_base: str,
    chat: str | None,
    allowed_sender_ids: tuple[int, ...],
    owner_id: int | None,
    session_prefix: str,
    cli_bin: str,
    restart: bool,
    dry_run: bool,
) -> None:
    """Launch per-agent listeners in separate tmux sessions."""
    tmux_check = subprocess.run(["tmux", "-V"], check=False, capture_output=True, text=True)
    if tmux_check.returncode != 0:
        raise click.ClickException("tmux is required for listen-tmux but was not found.")

    effective_allowed_ids = list(allowed_sender_ids)
    if not effective_allowed_ids and owner_id is not None:
        effective_allowed_ids = [owner_id]

    for name in names:
        if AGENT_NAME_PATTERN.match(name) is None:
            raise click.ClickException(f"Invalid --name '{name}'.")

        agent_home = _agent_home_path(home_base, name)
        config_path = _agent_config_path(agent_home)
        if not config_path.exists():
            raise click.ClickException(
                f"Missing config for agent '{name}'. Run 'tg-cli agents configure --name {name}' first."
            )

        data = _load_agent_config(config_path)
        effective_chat = _resolve_effective_chat(data, chat)
        if effective_chat is None:
            raise click.ClickException(
                f"No chat configured for agent '{name}'. Set default_chat or pass --chat."
            )

        listen_cmd = [cli_bin, "listen", "--chat", effective_chat]
        for sender_id in effective_allowed_ids:
            listen_cmd.extend(["--allowed-sender-id", str(sender_id)])

        session_name = _build_tmux_session_name(session_prefix, name)
        # Preserve PYTHONPATH so tg_cli remains importable under the swapped HOME.
        import site
        real_user_site = site.getusersitepackages()
        pypath_export = f"export PYTHONPATH={shlex.quote(real_user_site)}:$PYTHONPATH"
        path_export = f"export PATH=$HOME/.local/bin:$PATH"
        real_home_export = f"export TG_CLI_REAL_HOME={shlex.quote(os.path.expanduser('~'))}"
        shell_command = (
            f"{pypath_export}; {path_export}; {real_home_export}; "
            f"export HOME={shlex.quote(str(agent_home))}; exec {shlex.join(listen_cmd)}"
        )

        if dry_run:
            click.echo(f"tmux new-session -d -s {session_name} {shell_command}")
            continue

        has_session = subprocess.run(
            ["tmux", "has-session", "-t", session_name],
            check=False,
            capture_output=True,
            text=True,
        )
        if has_session.returncode == 0 and restart:
            subprocess.run(["tmux", "kill-session", "-t", session_name], check=True)
        elif has_session.returncode == 0 and not restart:
            click.echo(f"Session already exists, skipping: {session_name}")
            continue

        subprocess.run(
            ["tmux", "new-session", "-d", "-s", session_name, shell_command],
            check=True,
        )
        click.echo(f"Started listener session: {session_name}")
