"""Tests for tg_cli.client module."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tg_cli.client import AuthenticationError, get_client


class TestGetClient:
    def test_raises_when_no_session(self, tmp_config: Path, clean_env: None) -> None:
        with patch("tg_cli.client.SESSION_FILE", tmp_config / "tg_cli"):
            with pytest.raises(AuthenticationError, match="Not authenticated"):
                get_client()

    def test_raises_when_no_credentials(self, tmp_config: Path, clean_env: None) -> None:
        session_path = tmp_config / "tg_cli.session"
        session_path.write_bytes(b"fake-session")

        with patch("tg_cli.client.SESSION_FILE", tmp_config / "tg_cli"):
            with pytest.raises(AuthenticationError, match="API credentials"):
                get_client()

    def test_returns_client_when_configured(self, tmp_config: Path) -> None:
        from tg_cli.config import save_config

        save_config({"api_id": "12345", "api_hash": "abc123"})
        session_path = tmp_config / "tg_cli.session"
        session_path.write_bytes(b"fake-session")

        with (
            patch("tg_cli.client.SESSION_FILE", tmp_config / "tg_cli"),
            patch("tg_cli.client.get_config_value") as mock_gcv,
            patch("tg_cli.client.TelegramClient") as mock_tc,
        ):
            mock_gcv.side_effect = lambda key: {"api_id": "12345", "api_hash": "abc123"}.get(key)
            client = get_client()
            assert client is not None
            mock_tc.assert_called_once_with(
                str(tmp_config / "tg_cli"), 12345, "abc123"
            )

    def test_bootstraps_bot_session_when_session_missing(self, tmp_config: Path) -> None:
        with (
            patch("tg_cli.client.SESSION_FILE", tmp_config / "tg_cli"),
            patch("tg_cli.client.get_config_value") as mock_gcv,
            patch("tg_cli.client.TelegramClient") as mock_tc,
            patch("tg_cli.client._bootstrap_bot_session", new_callable=AsyncMock) as mock_bootstrap,
        ):
            bootstrap_client = MagicMock()
            runtime_client = MagicMock()
            mock_tc.side_effect = [bootstrap_client, runtime_client]
            mock_gcv.side_effect = lambda key: {
                "api_id": "12345",
                "api_hash": "abc123",
                "bot_token": "123:bot-token",
            }.get(key)

            session_path = tmp_config / "tg_cli.session"

            async def _bootstrap_and_create_session(_client: object, _token: str) -> None:
                session_path.write_bytes(b"bot-session")

            mock_bootstrap.side_effect = _bootstrap_and_create_session
            client = get_client()

            assert client is runtime_client
            assert mock_tc.call_count == 2
            mock_bootstrap.assert_awaited_once_with(bootstrap_client, "123:bot-token")

    def test_raises_clear_error_when_bot_bootstrap_fails(self, tmp_config: Path) -> None:
        with (
            patch("tg_cli.client.SESSION_FILE", tmp_config / "tg_cli"),
            patch("tg_cli.client.get_config_value") as mock_gcv,
            patch("tg_cli.client.TelegramClient"),
            patch(
                "tg_cli.client._bootstrap_bot_session",
                new_callable=AsyncMock,
                side_effect=RuntimeError("boom"),
            ),
        ):
            mock_gcv.side_effect = lambda key: {
                "api_id": "12345",
                "api_hash": "abc123",
                "bot_token": "123:bot-token",
            }.get(key)

            with pytest.raises(AuthenticationError, match="Bot authentication failed"):
                get_client()
