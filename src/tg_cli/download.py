"""Download file attachments from Telegram messages."""

import asyncio
import os
import sys
from typing import Any, Optional

import click
from telethon import TelegramClient  # type: ignore[import-untyped]

from tg_cli.client import AuthenticationError, get_client
from tg_cli.config import ensure_missing_required_config, resolve_config_value

PROGRESS_THRESHOLD = 1 * 1024 * 1024  # 1 MB


async def _download_file(
    client: TelegramClient,
    chat: str | int,
    message_id: int,
    output_dir: str,
) -> str:
    """Download a file attachment from a message and return the saved path."""
    async with client:
        entity = await client.get_entity(chat)
        messages = await client.get_messages(entity, ids=message_id)

        if not messages:
            raise ValueError(f"Message {message_id} not found.")

        message: Any = messages
        if isinstance(messages, list):
            message = messages[0]

        if message is None:
            raise ValueError(f"Message {message_id} not found.")

        if message.media is None:
            raise ValueError(f"Message {message_id} has no attachment.")

        os.makedirs(output_dir, exist_ok=True)

        file_size = 0
        doc = getattr(message.media, "document", None)
        if doc is not None:
            file_size = getattr(doc, "size", 0)
        else:
            photo = getattr(message.media, "photo", None)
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

            path = await message.download_media(
                file=output_dir,
                progress_callback=_progress_callback if show_progress else None,
            )
        finally:
            if progress_bar is not None:
                progress_bar.__exit__(None, None, None)

        if path is None:
            raise ValueError("Download failed: no file was saved.")

        return str(path)


@click.command("download")
@click.option("--chat", default=None, help="Chat username (@user) or numeric ID.")
@click.option("--message-id", required=True, type=int, help="ID of the message to download the attachment from.")
@click.option(
    "--output",
    default=None,
    type=click.Path(),
    help="Directory to save the file (default: current directory).",
)
def download(
    chat: Optional[str],
    message_id: int,
    output: Optional[str],
) -> None:
    """Download a file attachment from a Telegram message."""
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

    # Resolve output directory
    if output is None:
        output = "."

    try:
        client = get_client()
    except AuthenticationError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)

    try:
        saved_path = asyncio.run(
            _download_file(client, resolved_chat, message_id, output)
        )
        click.echo(f"Saved: {saved_path}")
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)
