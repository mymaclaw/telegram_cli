"""Fetch message history from a Telegram chat."""

import asyncio
import json
import sys
from datetime import datetime, timezone
from typing import Any, Optional

import click
from telethon import TelegramClient  # type: ignore[import-untyped]

from tg_cli.client import AuthenticationError, get_client
from tg_cli.config import ensure_missing_required_config, resolve_config_value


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
        return _format_file_size(filename, size)

    photo = getattr(message.media, "photo", None)
    if photo is not None:
        sizes = getattr(photo, "sizes", [])
        size = 0
        if sizes:
            last = sizes[-1]
            size = getattr(last, "size", 0)
        return _format_file_size("photo.jpg", size)

    return "[file: unknown]"


def _format_file_size(filename: str, size: int) -> str:
    """Format a filename and byte size into a readable string."""
    if size >= 1024 * 1024:
        size_str = f"{size / (1024 * 1024):.1f}MB"
    elif size >= 1024:
        size_str = f"{size / 1024:.1f}KB"
    else:
        size_str = f"{size}B"
    return f"[file: {filename} ({size_str})]"


def _format_history_message(message: Any) -> str:
    """Format a message as '[YYYY-MM-DD HH:MM:SS] <sender>: <text>'."""
    dt = message.date
    if dt is not None:
        ts = dt.strftime("%Y-%m-%d %H:%M:%S")
    else:
        ts = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    sender_name = str(message.sender_id or "unknown")
    if message.sender:
        s = message.sender
        first = getattr(s, "first_name", None) or ""
        last = getattr(s, "last_name", None) or ""
        name = f"{first} {last}".strip()
        if name:
            sender_name = name

    text = message.text or ""
    if message.media is not None:
        media_info = _format_media_info(message)
        if text:
            text = f"{text} {media_info}"
        else:
            text = media_info

    return f"[{ts}] <{sender_name}>: {text}"


def _message_to_dict(message: Any) -> dict[str, object]:
    """Convert a history message to a JSON-serializable dict."""
    dt = message.date
    if dt is not None:
        ts = dt.isoformat()
    else:
        ts = datetime.now(tz=timezone.utc).isoformat()

    sender_name = str(message.sender_id or "unknown")
    if message.sender:
        s = message.sender
        first = getattr(s, "first_name", None) or ""
        last = getattr(s, "last_name", None) or ""
        name = f"{first} {last}".strip()
        if name:
            sender_name = name

    return {
        "timestamp": ts,
        "sender_id": message.sender_id,
        "sender_name": sender_name,
        "message_id": message.id,
        "text": message.text or "",
        "has_media": message.media is not None,
    }


async def _fetch_history(
    client: TelegramClient,
    chat: str | int,
    limit: int,
    as_json: bool,
) -> None:
    """Fetch and display message history."""
    async with client:
        entity = await client.get_entity(chat)
        messages: list[Any] = []
        async for msg in client.iter_messages(entity, limit=limit):
            messages.append(msg)

        # Reverse to chronological order (oldest first)
        messages.reverse()

        for msg in messages:
            if as_json:
                click.echo(json.dumps(_message_to_dict(msg)))
            else:
                click.echo(_format_history_message(msg))


@click.command("history")
@click.option("--chat", default=None, help="Chat username (@user) or numeric ID.")
@click.option("--limit", "-n", default=20, type=int, help="Number of messages to fetch (default: 20).")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output messages as JSON lines.")
def history(
    chat: Optional[str],
    limit: int,
    as_json: bool,
) -> None:
    """Fetch recent message history from a Telegram chat."""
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
        client = get_client()
    except AuthenticationError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)

    try:
        asyncio.run(_fetch_history(client, resolved_chat, limit, as_json))
    except Exception as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)
