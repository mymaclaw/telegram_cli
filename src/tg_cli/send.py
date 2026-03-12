"""Send text messages and files via Telegram."""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any, Optional

import click
from telethon import TelegramClient  # type: ignore[import-untyped]

from tg_cli.client import AuthenticationError, get_client
from tg_cli.config import ensure_missing_required_config, resolve_config_value

FORMAT_PARSE_MODE: dict[str, Optional[str]] = {
    "text": None,
    "markdown": "md",
    "html": "html",
}

MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024  # 2 GB
PROGRESS_THRESHOLD = 1 * 1024 * 1024  # 1 MB


async def _send_message(
    client: TelegramClient,
    chat: str | int,
    message: str,
    parse_mode: Optional[str] = None,
) -> int:
    """Send a text message and return the message ID."""
    async with client:
        result = await client.send_message(chat, message, parse_mode=parse_mode)
        return int(result.id)


async def _send_file(
    client: TelegramClient,
    chat: str | int,
    file_path: str,
    caption: Optional[str] = None,
    message: Optional[str] = None,
    parse_mode: Optional[str] = None,
) -> int:
    """Send a file (and optionally a preceding message) and return the file message ID."""
    file_size = os.path.getsize(file_path)
    show_progress = file_size > PROGRESS_THRESHOLD

    async with client:
        # If --message and --file used together, send message first
        if message:
            await client.send_message(chat, message, parse_mode=parse_mode)

        progress_bar: Any = None
        if show_progress:
            progress_bar = click.progressbar(
                length=file_size,
                label="Uploading",
                width=40,
            )

        last_sent = 0

        def _progress_callback(sent: int, total: int) -> None:
            nonlocal last_sent
            if progress_bar is not None:
                delta = sent - last_sent
                if delta > 0:
                    progress_bar.update(delta)
                last_sent = sent

        try:
            if progress_bar is not None:
                progress_bar.__enter__()

            result = await client.send_file(
                chat,
                file_path,
                caption=caption,
                progress_callback=_progress_callback if show_progress else None,
            )
        finally:
            if progress_bar is not None:
                progress_bar.__exit__(None, None, None)

        return int(result.id)


@click.command("send")
@click.option("--chat", default=None, help="Chat username (@user) or numeric ID.")
@click.option("--message", "-m", default=None, help="Message text to send.")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "markdown", "html"], case_sensitive=False),
    default=None,
    help="Message format: text, markdown, or html (default: text).",
)
@click.option(
    "--file",
    "file_path",
    default=None,
    type=click.Path(),
    help="Path to a file to send as a document.",
)
@click.option("--caption", default=None, help="Caption for the file attachment.")
def send(
    chat: str | None,
    message: str | None,
    fmt: str | None,
    file_path: str | None,
    caption: str | None,
) -> None:
    """Send a text message or file to a Telegram chat."""
    ensure_missing_required_config()

    # Resolve chat
    chat = resolve_config_value("default_chat", cli_value=chat)
    if not chat:
        click.echo("Error: --chat is required (or set default_chat in config).", err=True)
        sys.exit(1)

    # Resolve format: option > config > default "text"
    fmt = resolve_config_value("message_format", cli_value=fmt) or "text"
    fmt = fmt.lower()
    if fmt not in FORMAT_PARSE_MODE:
        click.echo(f"Error: invalid format '{fmt}'. Choose from: text, markdown, html.", err=True)
        sys.exit(1)
    parse_mode = FORMAT_PARSE_MODE[fmt]

    # Validate file if provided
    if file_path is not None:
        path = Path(file_path)
        if not path.exists():
            click.echo(f"Error: file not found: {file_path}", err=True)
            sys.exit(1)
        file_size = path.stat().st_size
        if file_size > MAX_FILE_SIZE:
            click.echo(
                f"Error: file exceeds 2GB limit ({file_size / (1024**3):.1f}GB).",
                err=True,
            )
            sys.exit(1)

    # Resolve message: from option or stdin (only required if no --file)
    if message is None and file_path is None:
        if sys.stdin.isatty():
            click.echo("Error: --message is required or pipe text via stdin.", err=True)
            sys.exit(1)
        message = sys.stdin.read()

    if message is not None and not message and file_path is None:
        click.echo("Error: message is empty.", err=True)
        sys.exit(1)

    # Read message from stdin when piped and --file is also provided
    if message is None and file_path is not None and not sys.stdin.isatty():
        message = sys.stdin.read() or None

    # Resolve chat ID if numeric
    resolved_chat: str | int = chat
    try:
        resolved_chat = int(chat)
    except ValueError:
        pass

    try:
        client = get_client()
    except AuthenticationError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)

    try:
        if file_path is not None:
            msg_id = asyncio.run(
                _send_file(
                    client,
                    resolved_chat,
                    file_path,
                    caption=caption,
                    message=message,
                    parse_mode=parse_mode,
                )
            )
            click.echo(f"File sent (ID: {msg_id})")
        else:
            assert message is not None  # guaranteed by validation above
            msg_id = asyncio.run(
                _send_message(client, resolved_chat, message, parse_mode)
            )
            click.echo(f"Message sent (ID: {msg_id})")
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)
