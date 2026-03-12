"""Shared fixtures for tg-cli tests."""

import os
from pathlib import Path
from typing import Any, Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture()
def tmp_config(tmp_path: Path) -> Generator[Path, None, None]:
    """Provide a temporary config directory and patch CONFIG_DIR/CONFIG_FILE."""
    config_dir = tmp_path / ".tg-cli"
    config_dir.mkdir()
    config_file = config_dir / "config.toml"

    with (
        patch("tg_cli.config.CONFIG_DIR", config_dir),
        patch("tg_cli.config.CONFIG_FILE", config_file),
    ):
        yield config_dir


@pytest.fixture()
def clean_env() -> Generator[None, None, None]:
    """Remove all TG_CLI_* env vars for the duration of the test."""
    saved: dict[str, str] = {}
    for key in list(os.environ):
        if key.startswith("TG_CLI_"):
            saved[key] = os.environ.pop(key)
    yield
    os.environ.update(saved)


@pytest.fixture()
def mock_telegram_client() -> MagicMock:
    """Return a MagicMock that behaves like an async TelegramClient."""
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.is_user_authorized = AsyncMock(return_value=True)
    client.get_me = AsyncMock(return_value=MagicMock(first_name="Test"))
    client.send_message = AsyncMock(return_value=MagicMock(id=42))
    client.send_file = AsyncMock(return_value=MagicMock(id=43))
    client.get_entity = AsyncMock(return_value=MagicMock())
    client.get_messages = AsyncMock(return_value=[])
    client.iter_messages = MagicMock(return_value=_async_iter([]))
    return client


class _AsyncIter:
    """Helper to create an async iterator from a list."""

    def __init__(self, items: list[Any]) -> None:
        self._items = items
        self._index = 0

    def __aiter__(self) -> "_AsyncIter":
        return self

    async def __anext__(self) -> Any:
        if self._index >= len(self._items):
            raise StopAsyncIteration
        item = self._items[self._index]
        self._index += 1
        return item


def _async_iter(items: list[Any]) -> _AsyncIter:
    return _AsyncIter(items)
