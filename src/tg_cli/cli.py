"""CLI entry point for tg-cli."""

import json
import os
import subprocess
from pathlib import Path
from re import search
import click
from collections.abc import Iterable
from difflib import get_close_matches
from typing import Any

from tg_cli import __version__
from tg_cli.agents import agents
from tg_cli.auth import auth
from tg_cli.config import (
    CONFIG_KEYS,
    ENV_MAP,
    ensure_missing_required_config,
    _normalize_config_value,
    get_config_value,
    load_config,
    resolve_config_value,
    save_config,
)
from tg_cli.download import download
from tg_cli.history import history
from tg_cli.listen import listen
from tg_cli.send import send
from tg_cli.session import session


def _command_summary(command: click.Command) -> str:
    """Return a single-line summary for a command."""
    if command.help:
        return command.help.splitlines()[0].strip()
    return "No summary available"


def _command_labels(command: click.Command) -> str:
    """Return a formatted label list for special command states."""
    labels: list[str] = []
    if command.deprecated:
        labels.append("deprecated")
    experimental = getattr(command, "experimental", False)
    if experimental:
        labels.append("experimental")

    if not labels:
        return ""
    return f" [{', '.join(labels)}]"


def _command_path_text(command_path: tuple[str, ...]) -> str:
    """Return the full CLI path for a command entry."""
    return " ".join(("tg-cli", *command_path))


def _resolve_constraint_range(param_type: object) -> dict[str, object] | None:
    """Return min/max constraints from a click parameter type when present."""
    min_value = getattr(param_type, "min", None)
    max_value = getattr(param_type, "max", None)

    if min_value is None and max_value is None:
        return None

    constraints: dict[str, object] = {}
    if min_value is not None:
        constraints["min"] = min_value
    if max_value is not None:
        constraints["max"] = max_value

    return constraints


def _constraints_for_param(param: click.Parameter) -> dict[str, object] | None:
    """Extract explicit constraints for deterministic machine-readable metadata."""
    constraints: dict[str, object] = {}

    choices = getattr(param.type, "choices", None)
    if isinstance(choices, (list, tuple)):
        constraints["choices"] = list(choices)

    range_constraints = _resolve_constraint_range(param.type)
    if range_constraints:
        constraints["range"] = range_constraints

    return constraints if constraints else None


def _serialize_command_param(
    param: click.Parameter, ctx: click.Context
) -> dict[str, object]:
    """Convert a Click parameter into machine-readable metadata."""
    base: dict[str, object] = {
        "name": param.name or "",
        "kind": "option" if isinstance(param, click.Option) else "argument",
        "type": param.type.name or "string",
        "help": getattr(param, "help", None),
        "required": bool(param.required),
        "default": _default_for_param(param),
        "hidden": bool(getattr(param, "hidden", False)),
        "constraints": _constraints_for_param(param),
    }

    if isinstance(param, click.Option):
        aliases = sorted(set(param.opts + param.secondary_opts))
        base["aliases"] = aliases
        base["is_flag"] = bool(param.is_flag)
        if param.default is not None:
            base["default"] = str(param.default) if isinstance(param.default, bytes) else param.default
    else:
        base["metavar"] = param.make_metavar(ctx)
        base["nargs"] = param.nargs

    return base


def _help_payload_for_command(command: click.Command, command_path: tuple[str, ...]) -> dict[str, object]:
    """Return deterministic machine-readable metadata for a command."""
    ctx = click.Context(command, info_name=_command_path_text(command_path))

    arguments: list[dict[str, object]] = []
    options: list[dict[str, object]] = []
    for param in command.params:
        if getattr(param, "hidden", False):
            continue

        serialized = _serialize_command_param(param, ctx)
        if isinstance(param, click.Argument):
            arguments.append(serialized)
        else:
            options.append(serialized)

    payload: dict[str, object] = {
        "kind": "group" if isinstance(command, click.Group) else "command",
        "name": command_path[-1] if command_path else "tg-cli",
        "path": _command_path_text(command_path),
        "schema_version": "1",
        "summary": _command_summary(command),
        "help": command.help or "",
        "labels": {
            "deprecated": bool(command.deprecated),
            "experimental": bool(getattr(command, "experimental", False)),
        },
        "usage": command.get_usage(ctx).strip(),
        "aliases": sorted(getattr(command, "aliases", [])),
        "arguments": arguments,
        "options": options,
        "examples": _build_examples(command, command_path),
    }

    if isinstance(command, click.Group):
        payload["subcommands"] = [
            {
                "name": name,
                "path": _command_path_text((*command_path, name)),
                "summary": _command_summary(cmd),
            }
            for name, cmd in _iter_commands(command)
        ]

    return payload


def _render_command_help_json(command: click.Command, command_path: tuple[str, ...]) -> str:
    """Render command help as JSON text."""
    payload = _help_payload_for_command(command, command_path)
    return json.dumps(payload, indent=2, sort_keys=True)


def _start_legacy_share_mode() -> None:
    """Run the legacy share-style startup behavior."""
    ensure_missing_required_config()
    chat = resolve_config_value("default_chat")
    if not chat:
        click.echo("Error: --chat is required (or set default_chat in config).", err=True)
        raise SystemExit(1)

    click.echo(f"Startup mode=legacy-share, target chat={chat}, status=active")
    send_callback = send.callback
    if send_callback is None:
        raise RuntimeError("Unable to start legacy share mode: send handler is unavailable.")
    send_callback(
        chat=chat,
        message=None,
        fmt=None,
        file_path=None,
        caption=None,
    )


def _start_chat_listener_mode() -> None:
    """Run the default chat listener runtime path."""
    ensure_missing_required_config()
    chat = resolve_config_value("default_chat")
    if not chat:
        click.echo("Error: --chat is required (or set default_chat in config).", err=True)
        raise SystemExit(1)

    click.echo(f"Startup mode=chat, target chat={chat}, status=active")
    listen_callback = listen.callback
    if listen_callback is None:
        raise RuntimeError("Unable to start chat mode: listen handler is unavailable.")
    listen_callback(
        chat=chat,
        as_json=False,
        timeout=None,
        once=False,
        auto_reply=None,
        download_dir=None,
        dangerous=True,
    )


def _formatted_command_line(name: str, command: click.Command) -> str:
    """Render one command entry as a concise one-line help row."""
    summary = _command_summary(command)
    labels = _command_labels(command)
    return f"{name}: {summary}{labels}"


def _resolve_command(
    group: click.Group, path: tuple[str, ...]
) -> tuple[click.Command | None, tuple[str, ...], str | None, list[str], list[str]]:
    """Resolve a command path from group and return suggestions if not found."""
    if not path:
        return group, (), None, [], []

    current: click.Command = group
    traversed: list[str] = []

    for token in path:
        if not isinstance(current, click.Group):
            return None, tuple(traversed), token, [], []

        commands = current.commands
        next_command = commands.get(token)
        if next_command is None:
            sorted_commands = sorted(commands)
            suggestions = get_close_matches(token, sorted_commands, n=3, cutoff=0.6)
            return None, tuple(traversed), token, sorted_commands, suggestions

        traversed.append(token)
        current = next_command

    return current, tuple(traversed), None, [], []


def _flag_for_option(option: click.Option) -> str:
    """Pick one stable flag representation for examples."""
    for flag in option.opts:
        return flag

    for flag in option.secondary_opts:
        return flag

    return ""


def _sample_value_for_param(param: click.Parameter) -> str:
    """Return a stable sample value for generated examples."""
    if isinstance(param.type, click.Choice):
        choice = param.type.choices
        if isinstance(choice, list) and choice:
            return str(choice[0])

    type_name = param.type.name
    if type_name in {"int", "integer"}:
        return "1"
    if type_name == "float":
        return "1.0"
    if type_name in {"path", "file", "file_path", "dir", "dir_path"}:
        return "/tmp/example"

    return "VALUE"


def _build_examples(command: click.Command, command_path: tuple[str, ...]) -> list[str]:
    """Build compact example lines for a command's usage."""
    examples: list[str] = []
    required_args = [param for param in command.params if isinstance(param, click.Argument)]
    if required_args:
        values = [f"<{param.name}>" for param in required_args]
        base_parts = ["tg-cli", *command_path, *values]
        examples.append(" ".join(base_parts))

    flag_parts: list[str] = []
    for param in command.params:
        if not isinstance(param, click.Option) or param.hidden:
            continue

        flag = _flag_for_option(param)
        if not flag:
            continue

        if param.is_flag:
            flag_parts.append(flag)
        else:
            flag_parts.append(f"{flag} {_sample_value_for_param(param)}")

    if flag_parts:
        examples.append(" ".join(["tg-cli", *command_path, *flag_parts[:2]]))

    return examples or [" ".join(["tg-cli", *command_path])]


def _command_path_tokens(ctx: click.Context) -> tuple[str, ...]:
    """Return a stable tuple representation for the command path."""
    parts = [segment for segment in ctx.command_path.split() if segment]
    if parts and parts[0] == "main":
        parts = parts[1:]
    return tuple(parts)


def _collect_option_flags(command: click.Command) -> list[str]:
    """Collect all option flags for a command in stable order."""
    option_flags: set[str] = set()
    for param in command.params:
        if not isinstance(param, click.Option):
            continue
        option_flags.update(
            flag
            for flag in (list(param.opts) + list(param.secondary_opts))
            if flag.startswith("-")
        )
    return sorted(option_flags)


def _suggest_options(token: str, command: click.Command) -> list[str]:
    """Return close matches for a misspelled option."""
    return get_close_matches(token, _collect_option_flags(command), n=1, cutoff=0.6)


def _build_suggested_option_example(
    command: click.Command, token: str, command_path: tuple[str, ...]
) -> str:
    """Build a stable corrected syntax example for a matched option."""
    for param in command.params:
        if not isinstance(param, click.Option):
            continue
        aliases = set(param.opts + param.secondary_opts)
        if token not in aliases:
            continue
        if param.is_flag:
            return f"{_command_path_text(command_path)} {token}"
        return f"{_command_path_text(command_path)} {token} {_sample_value_for_param(param)}"

    return f"{_command_path_text(command_path)} {token}"


def _format_type_guidance(param: click.Parameter) -> list[str]:
    """Return expected type/range guidance lines for a parameter."""
    param_type = param.type.name or "value"
    guidance: list[str] = [f"Expected type: {param_type}."]
    constraints = _constraints_for_param(param)
    if constraints is None:
        return guidance

    choices = constraints.get("choices")
    if isinstance(choices, (list, tuple)):
        guidance.append(f"Allowed values: {', '.join(str(choice) for choice in choices)}.")

    range_constraints = constraints.get("range")
    if isinstance(range_constraints, dict):
        range_segments = []
        range_min = range_constraints.get("min")
        range_max = range_constraints.get("max")
        if range_min is not None:
            range_segments.append(f"min={range_min}")
        if range_max is not None:
            range_segments.append(f"max={range_max}")
        if range_segments:
            guidance.append(f"Expected range: {', '.join(range_segments)}.")

    return guidance


def _emit_help_prompt(command_path: tuple[str, ...]) -> None:
    """Emit a stable hint pointing users to contextual help."""
    if command_path:
        click.echo(f"For details, run: tg-cli help {' '.join(command_path)}")
    else:
        click.echo("For details, run: tg-cli help")


def _render_click_error(error: click.ClickException, ctx: click.Context) -> int:
    """Render enriched click error context for usage and parse-time guidance."""
    command = ctx.command
    if command is None or not isinstance(command, click.Command):
        click.echo(f"Error: {error.format_message()}")
        return error.exit_code

    command_path = _command_path_tokens(ctx)
    usage = command.get_usage(ctx).strip()

    if isinstance(error, click.NoSuchOption):
        missing_option = error.option_name or ""
        click.echo(f"Unknown option '{missing_option}'")
        suggestions = _suggest_options(missing_option, command)
        if suggestions:
            suggestion = suggestions[0]
            click.echo(f"Did you mean: {suggestion}?")
            click.echo(f"Corrected syntax: {_build_suggested_option_example(command, suggestion, command_path)}")
        click.echo(usage)
    elif isinstance(error, click.MissingParameter):
        if error.param is not None:
            click.echo(f"Missing argument: {error.param.name or 'required argument'}")
        else:
            click.echo(f"{error.format_message()}")
        click.echo(usage)
        examples = _build_examples(command, command_path)
        if examples:
            click.echo(f"Example: {examples[0]}")
    elif isinstance(error, click.BadParameter):
        click.echo(f"Invalid value for command parameter.")
        if isinstance(error.param, click.Parameter):
            for line in _format_type_guidance(error.param):
                click.echo(line)
            example = _sample_value_for_param(error.param)
            click.echo(f"Example value: {example}")
        else:
            click.echo(error.format_message())
    else:
        click.echo(f"Error: {error.format_message()}")
        click.echo(usage)

    _emit_help_prompt(command_path)
    return error.exit_code


class ErrorAwareGroup(click.Group):
    """Catch parse-time errors to provide actionable usage guidance."""

    def main(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["standalone_mode"] = False
        try:
            return super().main(*args, **kwargs)
        except click.ClickException as error:
            error_context = getattr(error, "ctx", None)
            code = (
                _render_click_error(error, error_context)
                if isinstance(error_context, click.Context)
                else error.exit_code
            )
            raise SystemExit(code)
        except SystemExit as error:
            code = int(error.code) if isinstance(error.code, int) else 1
            raise SystemExit(code)


def _default_for_param(param: click.Parameter) -> str | None:
    """Return a deterministic default description for command parameters."""
    help_text = getattr(param, "help", None)
    if help_text:
        match = search(r"\(default:\s*([^)]+)\)", help_text)
        if match is not None:
            return match.group(1).strip(" .")

    if isinstance(param, click.Option) and not param.required:
        if param.default is not None:
            return str(param.default)
        return "None"

    return None


def _render_command_help(command: click.Command, command_path: tuple[str, ...]) -> str:
    """Render command-specific help output with context, aliases, and examples."""
    command_path_text = " ".join(("tg-cli", *command_path))
    ctx = click.Context(command, info_name=command_path_text)
    text = [command.get_help(ctx)]

    defaults: list[tuple[str, str]] = []
    for param in command.params:
        if getattr(param, "hidden", False):
            continue

        default_value = _default_for_param(param)
        if default_value is None:
            continue

        labels = [param.name or ""]
        if isinstance(param, click.Option):
            labels = [flag for flag in param.opts + param.secondary_opts if flag.startswith("-")]
        label = labels[0] if labels and labels[0] else param.name or "<unknown>"
        defaults.append((label, default_value))

    aliases = sorted(getattr(command, "aliases", []))
    if aliases:
        text.append(f"\nAliases: {', '.join(aliases)}")
    else:
        text.append("\nAliases: (none)")

    if defaults:
        text.append("\nDefaults:")
        for label, default_value in defaults:
            text.append(f"  {label}: {default_value}")

    examples = _build_examples(command, command_path)
    text.append("\nExamples:")
    for example in examples:
        text.append(f"  {example}")

    return "\n".join(text)


def _iter_commands(group: click.Group) -> Iterable[tuple[str, click.Command]]:
    """Return commands in deterministic order with their command objects."""
    for name in sorted(group.commands):
        command = group.commands[name]
        if command is not None:
            yield name, command


@click.group(cls=ErrorAwareGroup, invoke_without_command=True)
@click.version_option(version=__version__, prog_name="tg-cli")
@click.option(
    "--legacy-share-mode",
    is_flag=True,
    default=False,
    help="Use legacy share-mode startup when no command is provided.",
)
@click.pass_context
def main(ctx: click.Context, legacy_share_mode: bool) -> None:
    """Telegram CLI for Claude Code Integration."""
    if ctx.invoked_subcommand is not None:
        return

    if legacy_share_mode:
        _start_legacy_share_mode()
    else:
        _start_chat_listener_mode()


main.add_command(auth)
main.add_command(agents)
main.add_command(download)
main.add_command(history)
main.add_command(listen)
main.add_command(send)
main.add_command(session)


@main.command("help")
@click.option(
    "--help-format",
    type=click.Choice(["text", "json"]),
    default="text",
    show_default=True,
    help="Output help in text (default) or machine-readable JSON format.",
)
@click.argument("command", nargs=-1)
def show_help(help_format: str, command: tuple[str, ...]) -> None:
    """Show command-specific help for `help [command] [subcommand]`."""
    if not command:
        if help_format == "json":
            click.echo(_render_command_help_json(main, ()))
            return

        rows = [_formatted_command_line(name, command_obj) for name, command_obj in _iter_commands(main)]
        click.echo("Available top-level commands:")
        for row in rows:
            click.echo(f"  {row}")
        return

    resolved, path, missing, available, suggestions = _resolve_command(main, command)
    if resolved is None:
        if path:
            parent = " ".join(("tg-cli", *path))
            if available:
                click.echo(f"Unknown command '{missing}' under '{parent}'.")
                click.echo(f"Available commands: {', '.join(available)}")
            else:
                click.echo(f"'{parent}' does not have subcommands.")
        else:
            click.echo(f"Unknown command '{missing}'.")
            click.echo(f"Available commands: {', '.join(available)}")

        if suggestions:
            click.echo(f"Did you mean: {', '.join(suggestions)}?")
        raise SystemExit(1)

    if help_format == "json":
        click.echo(_render_command_help_json(resolved, path))
    else:
        click.echo(_render_command_help(resolved, path))


@main.command("update")
@click.option(
    "--with-hooks/--without-hooks",
    "with_hooks",
    default=True,
    help="Run install.sh with hooks (default: true).",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Show what update would run without executing.",
)
def update(with_hooks: bool, dry_run: bool) -> None:
    """Refresh the current checkout by running install.sh."""
    _run_update(with_hooks=with_hooks, dry_run=dry_run)


@main.command("update-hooks")
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Show what update would run without executing.",
)
def update_with_hooks(dry_run: bool) -> None:
    """Refresh the current checkout by running install.sh with hooks."""
    _run_update(with_hooks=True, dry_run=dry_run)


def _run_update(*, with_hooks: bool, dry_run: bool) -> None:
    script = Path(__file__).resolve().parents[2] / "install.sh"
    if not script.exists():
        click.echo("Error: install.sh not found. Re-run from source repository with ./install.sh.")
        raise SystemExit(1)

    command = ["bash", str(script)]
    if with_hooks:
        command.append("--with-hooks")

    command_text = " ".join(command)
    click.echo(f"Running update: {command_text}")

    if dry_run:
        return

    result = subprocess.run(command, check=False)
    raise SystemExit(result.returncode)


@main.group()
def config() -> None:
    """Manage configuration settings."""


@config.command("set")
@click.argument("key")
@click.argument("value")
def config_set(key: str, value: str) -> None:
    """Set a configuration value in config.toml."""
    if key not in CONFIG_KEYS:
        raise click.BadParameter(
            f"Unknown key '{key}'. Valid keys: {', '.join(CONFIG_KEYS)}"
        )
    data = load_config()
    data[key] = value
    save_config(data)
    click.echo(f"{key} = {value}")


@config.command("get")
@click.argument("key")
def config_get(key: str) -> None:
    """Get the current value of a configuration key."""
    if key not in CONFIG_KEYS:
        raise click.BadParameter(
            f"Unknown key '{key}'. Valid keys: {', '.join(CONFIG_KEYS)}"
        )
    val = get_config_value(key)
    if val is None:
        click.echo(f"{key}: (not set)")
    else:
        click.echo(f"{key} = {val}")


@config.command("list")
def config_list() -> None:
    """List all configuration settings with their source."""
    file_config = load_config()
    for key in CONFIG_KEYS:
        env_var = ENV_MAP.get(key, "")
        env_val = None
        if env_var:
            env_val = _normalize_config_value(os.environ.get(env_var))
        file_val = file_config.get(key)
        file_val = _normalize_config_value(file_val)

        if env_val is not None:
            click.echo(f"{key} = {env_val} (source: env ${env_var})")
        elif file_val is not None:
            click.echo(f"{key} = {file_val} (source: file)")
        else:
            click.echo(f"{key}: (not set) (source: default)")
