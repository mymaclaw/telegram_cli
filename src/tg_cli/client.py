"""Telegram client helper for tg-cli."""

import asyncio
from pathlib import Path

from telethon import TelegramClient  # type: ignore[import-untyped]

from tg_cli.config import CONFIG_DIR, get_config_value

SESSION_FILE = CONFIG_DIR / "tg_cli"


class AuthenticationError(Exception):
    """Raised when the user is not authenticated."""


async def _bootstrap_bot_session(client: TelegramClient, bot_token: str) -> None:
    """Initialize and persist a bot session using the provided token."""
    await client.start(bot_token=bot_token)
    await client.disconnect()


def get_client() -> TelegramClient:
    """Return an authenticated TelegramClient.

    Raises AuthenticationError if the session file is missing or
    api_id / api_hash are not configured.
    """
    session_path = Path(f"{SESSION_FILE}.session")

    bot_token = get_config_value("bot_token")
    if not session_path.exists() and not bot_token:
        raise AuthenticationError(
            "Not authenticated. Run 'tg-cli auth' first to log in."
        )

    api_id = get_config_value("api_id")
    api_hash = get_config_value("api_hash")

    if not api_id or not api_hash:
        raise AuthenticationError(
            "API credentials not configured. Run 'tg-cli auth' to set up."
        )

    if not session_path.exists():
        if not bot_token:
            raise AuthenticationError(
                "Not authenticated. Run 'tg-cli auth' first to log in."
            )

        bootstrap_client = TelegramClient(str(SESSION_FILE), int(api_id), api_hash)
        try:
            asyncio.run(_bootstrap_bot_session(bootstrap_client, bot_token))
        except Exception as exc:  # pragma: no cover - exercised via tests
            raise AuthenticationError(
                "Bot authentication failed. Verify bot_token, api_id, and api_hash."
            ) from exc

        if not session_path.exists():
            raise AuthenticationError(
                "Bot authentication failed to create a session file. Re-run 'tg-cli auth --bot-token <token>'."
            )

    return TelegramClient(
        str(SESSION_FILE),
        int(api_id),
        api_hash,
    )
