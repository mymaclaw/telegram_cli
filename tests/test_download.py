"""Tests for tg_cli.download module."""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from tg_cli.cli import main
from tg_cli.config import save_config
from tg_cli.download import _download_file


@pytest.fixture(autouse=True)
def seed_required_config(tmp_config: Path) -> None:
    save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": "@seed-chat"})


class TestDownloadCommand:
    """Tests for the tg-cli download CLI command."""

    def test_download_requires_chat(self, tmp_config: Path, clean_env: None) -> None:
        """--chat is required when no default_chat is configured."""
        runner = CliRunner()
        save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": ""})
        result = runner.invoke(main, ["download", "--message-id", "1"])
        assert result.exit_code != 0
        assert "Missing required config keys" in result.output
        assert "default_chat" in result.output

    def test_download_requires_message_id(self, tmp_config: Path) -> None:
        """--message-id is required."""
        runner = CliRunner()
        result = runner.invoke(main, ["download", "--chat", "@user"])
        assert result.exit_code != 0
        assert "message-id" in result.output.lower() or result.exit_code == 2

    @patch("tg_cli.download.get_client")
    def test_download_auth_error(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Authentication error is reported clearly."""
        from tg_cli.client import AuthenticationError

        mock_get_client.side_effect = AuthenticationError("Not authenticated")

        runner = CliRunner()
        result = runner.invoke(
            main, ["download", "--chat", "@user", "--message-id", "1"]
        )
        assert result.exit_code != 0
        assert "Not authenticated" in result.output

    @patch("tg_cli.download.get_client")
    @patch("tg_cli.download._download_file")
    def test_download_success(
        self,
        mock_download: MagicMock,
        mock_get_client: MagicMock,
        tmp_config: Path,
    ) -> None:
        """Successful download prints the saved path."""
        mock_download.return_value = "/tmp/downloads/test.pdf"

        runner = CliRunner()
        result = runner.invoke(
            main, ["download", "--chat", "@user", "--message-id", "42"]
        )
        assert result.exit_code == 0
        assert "Saved: /tmp/downloads/test.pdf" in result.output

    @patch("tg_cli.download.get_client")
    @patch("tg_cli.download._download_file")
    def test_download_resolves_numeric_chat(
        self,
        mock_download: MagicMock,
        mock_get_client: MagicMock,
        tmp_config: Path,
    ) -> None:
        """Numeric chat IDs are resolved to int."""
        mock_download.return_value = "/tmp/file.txt"

        runner = CliRunner()
        result = runner.invoke(
            main, ["download", "--chat", "123456", "--message-id", "1"]
        )
        assert result.exit_code == 0
        call_args = mock_download.call_args
        assert call_args[0][1] == 123456

    @patch("tg_cli.download.get_client")
    @patch("tg_cli.download._download_file")
    def test_download_default_output_is_current_dir(
        self,
        mock_download: MagicMock,
        mock_get_client: MagicMock,
        tmp_config: Path,
    ) -> None:
        """Output defaults to current directory when --output is not specified."""
        mock_download.return_value = "./file.txt"

        runner = CliRunner()
        result = runner.invoke(
            main, ["download", "--chat", "@user", "--message-id", "1"]
        )
        assert result.exit_code == 0
        call_args = mock_download.call_args
        assert call_args[0][3] == "."  # output_dir

    @patch("tg_cli.download.get_client")
    @patch("tg_cli.download._download_file")
    def test_download_custom_output(
        self,
        mock_download: MagicMock,
        mock_get_client: MagicMock,
        tmp_config: Path,
    ) -> None:
        """--output specifies the download directory."""
        mock_download.return_value = "/my/dir/file.txt"

        runner = CliRunner()
        result = runner.invoke(
            main,
            ["download", "--chat", "@user", "--message-id", "1", "--output", "/my/dir"],
        )
        assert result.exit_code == 0
        call_args = mock_download.call_args
        assert call_args[0][3] == "/my/dir"

    @patch("tg_cli.download.get_client")
    @patch("tg_cli.download._download_file")
    def test_download_uses_default_chat_from_config(
        self,
        mock_download: MagicMock,
        mock_get_client: MagicMock,
        tmp_config: Path,
    ) -> None:
        """default_chat from config is used when --chat is omitted."""
        mock_download.return_value = "/tmp/file.txt"

        save_config(
            {"api_id": "api-id", "api_hash": "api-hash", "default_chat": "@fromconfig"}
        )

        runner = CliRunner()
        result = runner.invoke(main, ["download", "--message-id", "5"])
        assert result.exit_code == 0
        call_args = mock_download.call_args
        assert call_args[0][1] == "@fromconfig"

    @patch("tg_cli.download.get_client")
    @patch("tg_cli.download._download_file")
    def test_download_error_message_not_found(
        self,
        mock_download: MagicMock,
        mock_get_client: MagicMock,
        tmp_config: Path,
    ) -> None:
        """Error is shown when message is not found."""
        mock_download.side_effect = ValueError("Message 999 not found.")

        runner = CliRunner()
        result = runner.invoke(
            main, ["download", "--chat", "@user", "--message-id", "999"]
        )
        assert result.exit_code != 0
        assert "Message 999 not found" in result.output

    @patch("tg_cli.download.get_client")
    @patch("tg_cli.download._download_file")
    def test_download_error_no_attachment(
        self,
        mock_download: MagicMock,
        mock_get_client: MagicMock,
        tmp_config: Path,
    ) -> None:
        """Error is shown when message has no attachment."""
        mock_download.side_effect = ValueError("Message 1 has no attachment.")

        runner = CliRunner()
        result = runner.invoke(
            main, ["download", "--chat", "@user", "--message-id", "1"]
        )
        assert result.exit_code != 0
        assert "no attachment" in result.output


class TestDownloadFileAsync:
    """Tests for the _download_file async function."""

    def _make_message(
        self,
        has_media: bool = True,
        file_size: int = 500,
        filename: str = "doc.pdf",
    ) -> MagicMock:
        msg = MagicMock()
        if has_media:
            attr = MagicMock()
            attr.file_name = filename
            msg.media.document.attributes = [attr]
            msg.media.document.size = file_size
            msg.download_media = AsyncMock(return_value="/tmp/doc.pdf")
        else:
            msg.media = None
        return msg

    def test_download_file_success(
        self, mock_telegram_client: MagicMock
    ) -> None:
        """File is downloaded and path is returned."""
        msg = self._make_message()
        mock_telegram_client.get_messages = AsyncMock(return_value=msg)

        result = asyncio.run(
            _download_file(mock_telegram_client, "@user", 1, "/tmp")
        )
        assert result == "/tmp/doc.pdf"
        msg.download_media.assert_called_once()

    def test_download_file_message_not_found(
        self, mock_telegram_client: MagicMock
    ) -> None:
        """ValueError raised when message not found."""
        mock_telegram_client.get_messages = AsyncMock(return_value=None)

        with pytest.raises(ValueError, match="not found"):
            asyncio.run(
                _download_file(mock_telegram_client, "@user", 999, "/tmp")
            )

    def test_download_file_no_media(
        self, mock_telegram_client: MagicMock
    ) -> None:
        """ValueError raised when message has no media."""
        msg = self._make_message(has_media=False)
        mock_telegram_client.get_messages = AsyncMock(return_value=msg)

        with pytest.raises(ValueError, match="no attachment"):
            asyncio.run(
                _download_file(mock_telegram_client, "@user", 1, "/tmp")
            )

    def test_download_file_with_progress_for_large_file(
        self, mock_telegram_client: MagicMock
    ) -> None:
        """Progress callback is used for files larger than 1MB."""
        msg = self._make_message(file_size=2 * 1024 * 1024)
        mock_telegram_client.get_messages = AsyncMock(return_value=msg)

        asyncio.run(
            _download_file(mock_telegram_client, "@user", 1, "/tmp")
        )

        call_kwargs = msg.download_media.call_args[1]
        assert call_kwargs["progress_callback"] is not None

    def test_download_file_no_progress_for_small_file(
        self, mock_telegram_client: MagicMock
    ) -> None:
        """No progress callback for files smaller than 1MB."""
        msg = self._make_message(file_size=500)
        mock_telegram_client.get_messages = AsyncMock(return_value=msg)

        asyncio.run(
            _download_file(mock_telegram_client, "@user", 1, "/tmp")
        )

        call_kwargs = msg.download_media.call_args[1]
        assert call_kwargs["progress_callback"] is None

    def test_download_file_handles_list_response(
        self, mock_telegram_client: MagicMock
    ) -> None:
        """Handles when get_messages returns a list instead of single message."""
        msg = self._make_message()
        mock_telegram_client.get_messages = AsyncMock(return_value=[msg])

        result = asyncio.run(
            _download_file(mock_telegram_client, "@user", 1, "/tmp")
        )
        assert result == "/tmp/doc.pdf"

    def test_download_file_failed(
        self, mock_telegram_client: MagicMock
    ) -> None:
        """ValueError raised when download returns None."""
        msg = self._make_message()
        msg.download_media = AsyncMock(return_value=None)
        mock_telegram_client.get_messages = AsyncMock(return_value=msg)

        with pytest.raises(ValueError, match="Download failed"):
            asyncio.run(
                _download_file(mock_telegram_client, "@user", 1, "/tmp")
            )
