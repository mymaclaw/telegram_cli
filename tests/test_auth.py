"""Tests for tg_cli.auth module."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call, patch

from click.testing import CliRunner

from tg_cli import auth
from tg_cli.auth import _do_auth, _do_bot_auth
from tg_cli.cli import main


class TestAuthCommand:
    def test_auth_prompts_for_credentials_and_starts_auth_flow(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        runner = CliRunner()
        with (
            patch("tg_cli.auth.get_config_value") as mock_gcv,
            patch("tg_cli.auth.load_config", return_value={}) as mock_load,
            patch("tg_cli.auth.save_config") as mock_save,
            patch("tg_cli.auth.resolve_config_value", return_value=None),
            patch("tg_cli.auth.click.prompt", side_effect=["12345", "abc123"]),
            patch("tg_cli.auth._do_auth", new_callable=AsyncMock) as mock_do_auth,
        ):
            mock_gcv.side_effect = lambda key: {"api_id": None, "api_hash": None}.get(key)
            result = runner.invoke(main, ["auth"])

        assert result.exit_code == 0
        assert mock_gcv.call_count >= 2
        assert mock_load.called
        mock_save.assert_called_once_with({"api_id": "12345", "api_hash": "abc123"})
        mock_do_auth.assert_awaited_once_with(12345, "abc123")

    def test_auth_flow_is_commanded_when_config_present(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        runner = CliRunner()
        with (
            patch("tg_cli.auth.get_config_value") as mock_gcv,
            patch("tg_cli.auth.resolve_config_value", return_value=None),
            patch("tg_cli.auth.click.prompt") as mock_prompt,
            patch("tg_cli.auth._do_auth", new_callable=AsyncMock) as mock_do_auth,
        ):
            mock_gcv.side_effect = lambda key: {"api_id": "67890", "api_hash": "def456"}.get(key)
            result = runner.invoke(main, ["auth"])

        assert result.exit_code == 0
        assert mock_gcv.call_count >= 2
        mock_prompt.assert_not_called()
        mock_do_auth.assert_awaited_once_with(67890, "def456")

    def test_auth_bot_token_path(self, tmp_config: Path, clean_env: None) -> None:
        runner = CliRunner()
        with (
            patch("tg_cli.auth.get_config_value") as mock_gcv,
            patch("tg_cli.auth.load_config", return_value={}),
            patch("tg_cli.auth.save_config") as mock_save,
            patch("tg_cli.auth.resolve_config_value", return_value="123:bot-token"),
            patch("tg_cli.auth.click.prompt", side_effect=["12345", "abc123"]),
            patch("tg_cli.auth._do_bot_auth", new_callable=AsyncMock) as mock_do_bot_auth,
            patch("tg_cli.auth._do_auth", new_callable=AsyncMock) as mock_do_auth,
        ):
            mock_gcv.side_effect = lambda key: {"api_id": None, "api_hash": None}.get(key)
            result = runner.invoke(main, ["auth", "--bot-token", "123:bot-token"])

        assert result.exit_code == 0
        mock_save.assert_called_once_with(
            {"api_id": "12345", "api_hash": "abc123", "bot_token": "123:bot-token"}
        )
        mock_do_bot_auth.assert_awaited_once_with(12345, "abc123", "123:bot-token")
        mock_do_auth.assert_not_awaited()


class TestDoAuthFlow:
    def _make_client(self, *, authorized: bool = False) -> MagicMock:
        client = MagicMock()
        client.connect = AsyncMock()
        client.disconnect = AsyncMock()
        client.is_user_authorized = AsyncMock(return_value=authorized)
        client.get_me = AsyncMock(return_value=MagicMock(first_name="Test User"))
        client.send_code_request = AsyncMock()
        client.sign_in = AsyncMock()
        return client

    def test_do_auth_requests_code_and_signs_in(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        client = self._make_client()
        with (
            patch("tg_cli.auth.TelegramClient", return_value=client) as mock_tc,
            patch("tg_cli.auth.click.prompt", side_effect=["+15550001111", "654321"]),
            patch("tg_cli.auth.click.echo") as mock_echo,
        ):
            asyncio.run(_do_auth(12345, "abc123"))

        assert mock_tc.call_count == 1
        client.connect.assert_awaited_once()
        client.is_user_authorized.assert_awaited_once()
        client.send_code_request.assert_awaited_once_with("+15550001111")
        client.sign_in.assert_awaited_once_with("+15550001111", "654321")
        mock_echo.assert_any_call("Authenticated as Test User.")
        client.disconnect.assert_awaited_once()

    def test_do_auth_handles_already_authorized_session(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        client = self._make_client(authorized=True)
        with (
            patch("tg_cli.auth.TelegramClient", return_value=client),
            patch("tg_cli.auth.click.confirm", return_value=False),
            patch("tg_cli.auth.click.prompt") as mock_prompt,
            patch("tg_cli.auth.click.echo") as mock_echo,
        ):
            asyncio.run(_do_auth(12345, "abc123"))

        mock_echo.assert_any_call("Already authenticated as Test User.")
        client.send_code_request.assert_not_awaited()
        client.sign_in.assert_not_awaited()
        mock_prompt.assert_not_called()

    def test_do_auth_prompts_for_2fa_password_when_needed(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        client = self._make_client()
        client.sign_in = AsyncMock(
            side_effect=[auth.SessionPasswordNeededError(""), None]
        )

        with (
            patch("tg_cli.auth.TelegramClient", return_value=client),
            patch(
                "tg_cli.auth.click.prompt",
                side_effect=["+15550001111", "654321", "passphrase"],
            ),
            patch("tg_cli.auth.click.echo") as mock_echo,
        ):
            asyncio.run(_do_auth(12345, "abc123"))

        client.sign_in.assert_has_awaits(
            [
                call("+15550001111", "654321"),
                call(password="passphrase"),
            ]
        )
        mock_echo.assert_any_call("Authenticated as Test User.")


class TestDoBotAuthFlow:
    def test_do_bot_auth_uses_token_and_reports_identity(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        client = MagicMock()
        client.start = AsyncMock()
        client.disconnect = AsyncMock()
        client.get_me = AsyncMock(return_value=MagicMock(username="agent_planner"))

        with (
            patch("tg_cli.auth.TelegramClient", return_value=client) as mock_tc,
            patch("tg_cli.auth.click.echo") as mock_echo,
        ):
            asyncio.run(_do_bot_auth(12345, "abc123", "123:bot-token"))

        mock_tc.assert_called_once()
        client.start.assert_awaited_once_with(bot_token="123:bot-token")
        mock_echo.assert_any_call("Authenticated bot as @agent_planner.")
        client.disconnect.assert_awaited_once()
