"""Tests for tg_cli.history module."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from click.testing import CliRunner
import pytest

from tg_cli.cli import main
from tg_cli.config import save_config
from tg_cli.history import (
    _format_file_size,
    _format_history_message,
    _format_media_info,
    _message_to_dict,
)


@pytest.fixture(autouse=True)
def seed_required_config(tmp_config: Path) -> None:
    save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": "@seed-chat"})


class TestFormatFileSize:
    def test_bytes(self) -> None:
        assert _format_file_size("tiny.txt", 500) == "[file: tiny.txt (500B)]"

    def test_kilobytes(self) -> None:
        result = _format_file_size("doc.pdf", 2048)
        assert "2.0KB" in result

    def test_megabytes(self) -> None:
        result = _format_file_size("big.zip", 5 * 1024 * 1024)
        assert "5.0MB" in result


class TestFormatMediaInfo:
    def test_no_media(self) -> None:
        msg = MagicMock()
        msg.media = None
        assert _format_media_info(msg) == ""

    def test_document_with_filename(self) -> None:
        msg = MagicMock()
        attr = MagicMock()
        attr.file_name = "report.pdf"
        msg.media.document.attributes = [attr]
        msg.media.document.size = 2048
        msg.media.photo = None
        result = _format_media_info(msg)
        assert "report.pdf" in result
        assert "2.0KB" in result

    def test_photo_media(self) -> None:
        msg = MagicMock()
        msg.media.document = None
        size_obj = MagicMock()
        size_obj.size = 50000
        msg.media.photo.sizes = [size_obj]
        result = _format_media_info(msg)
        assert "photo.jpg" in result
        assert "48.8KB" in result

    def test_unknown_media_type(self) -> None:
        msg = MagicMock()
        msg.media.document = None
        msg.media.photo = None
        result = _format_media_info(msg)
        assert result == "[file: unknown]"


class TestFormatHistoryMessage:
    def _make_message(
        self,
        text: str = "hello",
        sender_name: str = "Alice",
        dt: datetime | None = None,
    ) -> MagicMock:
        msg = MagicMock()
        msg.date = dt or datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        msg.text = text
        msg.media = None
        msg.sender_id = 123
        sender = MagicMock()
        sender.first_name = sender_name
        sender.last_name = None
        msg.sender = sender
        return msg

    def test_basic_format(self) -> None:
        msg = self._make_message()
        result = _format_history_message(msg)
        assert "[2025-01-15 12:00:00]" in result
        assert "<Alice>" in result
        assert "hello" in result

    def test_no_sender(self) -> None:
        msg = self._make_message()
        msg.sender = None
        msg.sender_id = 999
        result = _format_history_message(msg)
        assert "999" in result

    def test_no_date_uses_now(self) -> None:
        msg = self._make_message()
        msg.date = None
        result = _format_history_message(msg)
        assert "[" in result  # Still has timestamp brackets

    def test_message_with_media_appends_file_info(self) -> None:
        """Media messages include attachment metadata in text output."""
        msg = self._make_message(text="see attached")
        attr = MagicMock()
        attr.file_name = "data.csv"
        msg.media = MagicMock()
        msg.media.document.attributes = [attr]
        msg.media.document.size = 1024
        msg.media.photo = None
        result = _format_history_message(msg)
        assert "see attached" in result
        assert "[file: data.csv" in result

    def test_media_only_message_shows_file_info(self) -> None:
        """Media message with no text shows only file info."""
        msg = self._make_message(text="")
        msg.text = ""
        attr = MagicMock()
        attr.file_name = "image.png"
        msg.media = MagicMock()
        msg.media.document.attributes = [attr]
        msg.media.document.size = 5 * 1024 * 1024
        msg.media.photo = None
        result = _format_history_message(msg)
        assert "[file: image.png (5.0MB)]" in result


class TestMessageToDict:
    def test_returns_all_fields(self) -> None:
        msg = MagicMock()
        msg.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        msg.text = "test message"
        msg.media = None
        msg.sender_id = 456
        msg.id = 789
        sender = MagicMock()
        sender.first_name = "Bob"
        sender.last_name = "Smith"
        msg.sender = sender

        result = _message_to_dict(msg)
        assert result["sender_name"] == "Bob Smith"
        assert result["message_id"] == 789
        assert result["text"] == "test message"
        assert result["has_media"] is False
        assert "2025-06-01" in str(result["timestamp"])

    def test_has_media_flag(self) -> None:
        msg = MagicMock()
        msg.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        msg.text = ""
        msg.media = MagicMock()
        msg.sender_id = 100
        msg.id = 200
        msg.sender = None

        result = _message_to_dict(msg)
        assert result["has_media"] is True

    def test_no_sender_uses_id(self) -> None:
        msg = MagicMock()
        msg.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        msg.text = "hi"
        msg.media = None
        msg.sender_id = 42
        msg.id = 1
        msg.sender = None

        result = _message_to_dict(msg)
        assert result["sender_name"] == "42"
        assert result["sender_id"] == 42


class TestHistoryCommand:
    """Tests for the tg-cli history CLI command."""

    def test_history_requires_chat(self, tmp_config: Path, clean_env: None) -> None:
        """--chat is required when no default_chat is configured."""
        runner = CliRunner()
        save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": ""})
        result = runner.invoke(main, ["history"])
        assert result.exit_code != 0
        assert "Missing required config keys" in result.output
        assert "default_chat" in result.output

    @patch("tg_cli.history.get_client")
    def test_history_auth_error(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Authentication error is reported clearly."""
        from tg_cli.client import AuthenticationError

        mock_get_client.side_effect = AuthenticationError("Not authenticated")

        runner = CliRunner()
        result = runner.invoke(main, ["history", "--chat", "@user"])
        assert result.exit_code != 0
        assert "Not authenticated" in result.output

    @patch("tg_cli.history.get_client")
    @patch("tg_cli.history._fetch_history")
    def test_history_resolves_numeric_chat(
        self, mock_fetch: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Numeric chat IDs are resolved to int."""
        mock_fetch_async = AsyncMock()
        mock_fetch.side_effect = mock_fetch_async

        runner = CliRunner()
        result = runner.invoke(main, ["history", "--chat", "123456"])
        assert result.exit_code == 0
        call_args = mock_fetch.call_args
        assert call_args[0][1] == 123456

    @patch("tg_cli.history.get_client")
    @patch("tg_cli.history._fetch_history")
    def test_history_string_chat_stays_string(
        self, mock_fetch: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """String usernames are kept as strings."""
        mock_fetch_async = AsyncMock()
        mock_fetch.side_effect = mock_fetch_async

        runner = CliRunner()
        result = runner.invoke(main, ["history", "--chat", "@mychannel"])
        assert result.exit_code == 0
        call_args = mock_fetch.call_args
        assert call_args[0][1] == "@mychannel"

    @patch("tg_cli.history.get_client")
    @patch("tg_cli.history._fetch_history")
    def test_history_default_limit_is_20(
        self, mock_fetch: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Default limit is 20 when --limit is not specified."""
        mock_fetch_async = AsyncMock()
        mock_fetch.side_effect = mock_fetch_async

        runner = CliRunner()
        result = runner.invoke(main, ["history", "--chat", "@user"])
        assert result.exit_code == 0
        call_args = mock_fetch.call_args
        assert call_args[0][2] == 20  # limit=20

    @patch("tg_cli.history.get_client")
    @patch("tg_cli.history._fetch_history")
    def test_history_custom_limit(
        self, mock_fetch: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """--limit value is forwarded to _fetch_history."""
        mock_fetch_async = AsyncMock()
        mock_fetch.side_effect = mock_fetch_async

        runner = CliRunner()
        result = runner.invoke(main, ["history", "--chat", "@user", "--limit", "50"])
        assert result.exit_code == 0
        call_args = mock_fetch.call_args
        assert call_args[0][2] == 50

    @patch("tg_cli.history.get_client")
    @patch("tg_cli.history._fetch_history")
    def test_history_passes_json_flag(
        self, mock_fetch: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """--json flag is forwarded to _fetch_history."""
        mock_fetch_async = AsyncMock()
        mock_fetch.side_effect = mock_fetch_async

        runner = CliRunner()
        result = runner.invoke(main, ["history", "--chat", "@user", "--json"])
        assert result.exit_code == 0
        call_args = mock_fetch.call_args
        assert call_args[0][3] is True  # as_json=True

    @patch("tg_cli.history.get_client")
    @patch("tg_cli.history._fetch_history")
    def test_history_uses_default_chat_from_config(
        self, mock_fetch: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """default_chat from config is used when --chat is omitted."""
        mock_fetch_async = AsyncMock()
        mock_fetch.side_effect = mock_fetch_async

        save_config(
            {"api_id": "api-id", "api_hash": "api-hash", "default_chat": "@fromconfig"}
        )

        runner = CliRunner()
        result = runner.invoke(main, ["history"])
        assert result.exit_code == 0
        call_args = mock_fetch.call_args
        assert call_args[0][1] == "@fromconfig"

    @patch("tg_cli.history.get_client")
    @patch("tg_cli.history._fetch_history")
    def test_history_short_limit_flag(
        self, mock_fetch: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """-n shorthand works for --limit."""
        mock_fetch_async = AsyncMock()
        mock_fetch.side_effect = mock_fetch_async

        runner = CliRunner()
        result = runner.invoke(main, ["history", "--chat", "@user", "-n", "5"])
        assert result.exit_code == 0
        call_args = mock_fetch.call_args
        assert call_args[0][2] == 5
