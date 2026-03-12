"""Telegram authentication flow for tg-cli."""

import asyncio
from pathlib import Path

import click
from telethon import TelegramClient  # type: ignore[import-untyped]
from telethon.errors import SessionPasswordNeededError as _SessionPasswordNeededError  # type: ignore[import-untyped]

# Re-export for explicit module attribute access in tests/type checking.
SessionPasswordNeededError = _SessionPasswordNeededError

from tg_cli.client import SESSION_FILE
from tg_cli.config import (
    CONFIG_DIR,
    get_config_value,
    load_config,
    resolve_config_value,
    save_config,
)


async def _do_auth(api_id: int, api_hash: str) -> None:
    """Run the interactive Telethon authentication flow."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(SESSION_FILE), api_id, api_hash)
    await client.connect()

    if await client.is_user_authorized():
        me = await client.get_me()
        name = getattr(me, "first_name", None) or "User"
        click.echo(f"Already authenticated as {name}.")
        reauth = click.confirm("Do you want to re-authenticate?", default=False)
        if not reauth:
            await client.disconnect()
            return

    phone = click.prompt("Enter your phone number (with country code)")
    await client.send_code_request(phone)
    code = click.prompt("Enter the login code sent to your Telegram")

    try:
        await client.sign_in(phone, code)
    except SessionPasswordNeededError:
        password = click.prompt("Enter your 2FA password", hide_input=True)
        await client.sign_in(password=password)

    me = await client.get_me()
    name = getattr(me, "first_name", None) or "User"
    click.echo(f"Authenticated as {name}.")
    await client.disconnect()


async def _do_bot_auth(api_id: int, api_hash: str, bot_token: str) -> None:
    """Run bot-token based authentication flow."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(SESSION_FILE), api_id, api_hash)
    await client.start(bot_token=bot_token)
    me = await client.get_me()
    username = getattr(me, "username", None)
    if username:
        click.echo(f"Authenticated bot as @{username}.")
    else:
        name = getattr(me, "first_name", None) or "Bot"
        click.echo(f"Authenticated bot as {name}.")
    await client.disconnect()


@click.command("auth")
@click.option(
    "--bot-token",
    default=None,
    help="Authenticate as a bot using BotFather token instead of phone/SMS login.",
)
def auth(bot_token: str | None) -> None:
    """Authenticate with Telegram user account or bot token."""
    api_id_str = get_config_value("api_id")
    api_hash = get_config_value("api_hash")
    resolved_bot_token = resolve_config_value("bot_token", cli_value=bot_token)

    cfg = load_config()

    if not api_id_str:
        api_id_str = click.prompt("Enter your Telegram API ID")
        cfg["api_id"] = api_id_str
    if not api_hash:
        api_hash = click.prompt("Enter your Telegram API Hash")
        cfg["api_hash"] = api_hash
    if bot_token:
        cfg["bot_token"] = bot_token

    # Save credentials to config after prompting
    if "api_id" in cfg or "api_hash" in cfg or "bot_token" in cfg:
        save_config(cfg)
        click.echo("API credentials saved to config.toml.")

    try:
        api_id = int(api_id_str)
    except (ValueError, TypeError):
        raise click.ClickException("API ID must be a numeric value.")

    if resolved_bot_token:
        asyncio.run(_do_bot_auth(api_id, api_hash, resolved_bot_token))
        return

    asyncio.run(_do_auth(api_id, api_hash))
