"""Tests for tg_cli.send module."""

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from click.testing import CliRunner
import pytest

from tg_cli.cli import main
from tg_cli.config import save_config


@pytest.fixture(autouse=True)
def seed_required_config(tmp_config: Path) -> None:
    save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": "@seed-chat"})


class TestSendCommand:
    def test_send_requires_chat(self, tmp_config: Path, clean_env: None) -> None:
        runner = CliRunner()
        save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": ""})
        result = runner.invoke(main, ["send", "-m", "hello"])
        assert result.exit_code != 0
        assert "Missing required config keys" in result.output
        assert "default_chat" in result.output

    def test_send_requires_message_or_file(self, tmp_config: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chat", "@user"], input="")
        assert result.exit_code != 0

    def test_send_file_not_found(self, tmp_config: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chat", "@user", "--file", "/nonexistent"])
        assert result.exit_code != 0
        assert "not found" in result.output

    @patch("tg_cli.send.get_client")
    def test_send_text_message(self, mock_get_client: MagicMock, tmp_config: Path) -> None:
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=42))
        mock_get_client.return_value = client

        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chat", "@user", "-m", "hello"])
        assert result.exit_code == 0
        assert "Message sent" in result.output
        assert "42" in result.output

    @patch("tg_cli.send.get_client")
    def test_send_with_format(self, mock_get_client: MagicMock, tmp_config: Path) -> None:
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=100))
        mock_get_client.return_value = client

        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user", "-m", "**bold**", "--format", "markdown"]
        )
        assert result.exit_code == 0
        client.send_message.assert_called_once()
        call_kwargs = client.send_message.call_args
        assert call_kwargs[1]["parse_mode"] == "md"


    @patch("tg_cli.send.get_client")
    def test_send_with_numeric_chat_id(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=55))
        mock_get_client.return_value = client

        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chat", "123456", "-m", "hi"])
        assert result.exit_code == 0
        assert "Message sent" in result.output
        # Verify chat was resolved to int
        call_args = client.send_message.call_args
        assert call_args[0][0] == 123456

    @patch("tg_cli.send.get_client")
    def test_send_from_stdin(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=77))
        mock_get_client.return_value = client

        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user"], input="piped message"
        )
        assert result.exit_code == 0
        assert "Message sent" in result.output
        call_args = client.send_message.call_args
        assert call_args[0][1] == "piped message"

    @patch("tg_cli.send.get_client")
    def test_send_auth_error(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        from tg_cli.client import AuthenticationError

        mock_get_client.side_effect = AuthenticationError("Not authenticated")

        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chat", "@user", "-m", "hello"])
        assert result.exit_code != 0
        assert "Not authenticated" in result.output

    @patch("tg_cli.send.get_client")
    def test_send_output_includes_message_id(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=9999))
        mock_get_client.return_value = client

        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chat", "@user", "-m", "test"])
        assert result.exit_code == 0
        assert "9999" in result.output


class TestSendFormatParsing:
    def test_format_map_has_all_modes(self) -> None:
        from tg_cli.send import FORMAT_PARSE_MODE

        assert "text" in FORMAT_PARSE_MODE
        assert "markdown" in FORMAT_PARSE_MODE
        assert "html" in FORMAT_PARSE_MODE
        assert FORMAT_PARSE_MODE["text"] is None
        assert FORMAT_PARSE_MODE["markdown"] == "md"
        assert FORMAT_PARSE_MODE["html"] == "html"

    @patch("tg_cli.send.get_client")
    def test_default_format_is_plain_text(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Default send format is plain text when no --format is provided."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=10))
        mock_get_client.return_value = client

        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chat", "@user", "-m", "plain text"])
        assert result.exit_code == 0
        call_kwargs = client.send_message.call_args[1]
        assert call_kwargs["parse_mode"] is None

    @patch("tg_cli.send.get_client")
    def test_markdown_format_sends_md_parse_mode(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """--format markdown sends parse_mode='md' to Telethon."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=11))
        mock_get_client.return_value = client

        markdown_msg = "**bold** _italic_ `code` [link](https://example.com)"
        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user", "-m", markdown_msg, "--format", "markdown"]
        )
        assert result.exit_code == 0
        call_kwargs = client.send_message.call_args[1]
        assert call_kwargs["parse_mode"] == "md"
        # Verify the full markdown content is passed through unchanged
        assert client.send_message.call_args[0][1] == markdown_msg

    @patch("tg_cli.send.get_client")
    def test_html_format_sends_html_parse_mode(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """--format html sends parse_mode='html' to Telethon."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=12))
        mock_get_client.return_value = client

        html_msg = "<b>bold</b> <i>italic</i> <code>code</code> <a href='https://example.com'>link</a>"
        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user", "-m", html_msg, "--format", "html"]
        )
        assert result.exit_code == 0
        call_kwargs = client.send_message.call_args[1]
        assert call_kwargs["parse_mode"] == "html"
        # Verify HTML content is passed through unchanged
        assert client.send_message.call_args[0][1] == html_msg

    @patch("tg_cli.send.get_client")
    def test_markdown_code_block_passed_through(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Verify code blocks are passed through correctly with markdown format."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=13))
        mock_get_client.return_value = client

        code_msg = "```python\ndef hello():\n    print('world')\n```"
        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user", "-m", code_msg, "--format", "markdown"]
        )
        assert result.exit_code == 0
        assert client.send_message.call_args[0][1] == code_msg
        assert client.send_message.call_args[1]["parse_mode"] == "md"


class TestSendFileAttachment:
    """Tests for US-004: Send file attachments via CLI."""

    def test_send_file_not_found_error(self, tmp_config: Path) -> None:
        """Reject missing file paths with a clear error."""
        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user", "--file", "/nonexistent/file.txt"]
        )
        assert result.exit_code != 0
        assert "not found" in result.output

    @patch("tg_cli.send.get_client")
    def test_send_file_success(
        self, mock_get_client: MagicMock, tmp_config: Path, tmp_path: Path
    ) -> None:
        """Upload a file via --file option."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_file = AsyncMock(return_value=MagicMock(id=200))
        mock_get_client.return_value = client

        test_file = tmp_path / "test.txt"
        test_file.write_text("file content")

        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user", "--file", str(test_file)]
        )
        assert result.exit_code == 0
        assert "File sent" in result.output
        assert "200" in result.output
        client.send_file.assert_called_once()

    @patch("tg_cli.send.get_client")
    def test_send_file_with_caption(
        self, mock_get_client: MagicMock, tmp_config: Path, tmp_path: Path
    ) -> None:
        """Support optional --caption text for file messages."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_file = AsyncMock(return_value=MagicMock(id=201))
        mock_get_client.return_value = client

        test_file = tmp_path / "doc.pdf"
        test_file.write_bytes(b"pdf content")

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "send",
                "--chat",
                "@user",
                "--file",
                str(test_file),
                "--caption",
                "My document",
            ],
        )
        assert result.exit_code == 0
        assert "File sent" in result.output
        call_kwargs = client.send_file.call_args[1]
        assert call_kwargs["caption"] == "My document"

    def test_send_file_exceeds_size_limit(
        self, tmp_config: Path, tmp_path: Path
    ) -> None:
        """Reject files larger than Telegram attachment limits with a clear error."""
        from tg_cli.send import MAX_FILE_SIZE

        test_file = tmp_path / "huge.bin"
        test_file.write_bytes(b"x")  # Create file first

        # Patch only the stat result's st_size to simulate a >2GB file
        original_stat = Path.stat

        def fake_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
            result = original_stat(self, *args, **kwargs)
            if self.name == "huge.bin":
                mock_result = MagicMock(wraps=result)
                mock_result.st_size = MAX_FILE_SIZE + 1
                return mock_result
            return result

        with patch.object(Path, "stat", fake_stat):
            runner = CliRunner()
            result = runner.invoke(
                main, ["send", "--chat", "@user", "--file", str(test_file)]
            )
        assert result.exit_code != 0
        assert "2GB" in result.output or "limit" in result.output.lower()

    @patch("tg_cli.send.get_client")
    def test_send_file_with_progress_callback(
        self, mock_get_client: MagicMock, tmp_config: Path, tmp_path: Path
    ) -> None:
        """Display upload progress for large file transfers."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_file = AsyncMock(return_value=MagicMock(id=202))
        mock_get_client.return_value = client

        # Create a file larger than PROGRESS_THRESHOLD (1MB)
        test_file = tmp_path / "large.bin"
        test_file.write_bytes(b"x" * (2 * 1024 * 1024))  # 2MB

        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user", "--file", str(test_file)]
        )
        assert result.exit_code == 0
        assert "File sent" in result.output
        # Verify progress_callback was passed for large files
        call_kwargs = client.send_file.call_args[1]
        assert call_kwargs["progress_callback"] is not None

    @patch("tg_cli.send.get_client")
    def test_send_file_small_no_progress(
        self, mock_get_client: MagicMock, tmp_config: Path, tmp_path: Path
    ) -> None:
        """Small files should not show progress bar."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_file = AsyncMock(return_value=MagicMock(id=203))
        mock_get_client.return_value = client

        test_file = tmp_path / "small.txt"
        test_file.write_text("small file")

        runner = CliRunner()
        result = runner.invoke(
            main, ["send", "--chat", "@user", "--file", str(test_file)]
        )
        assert result.exit_code == 0
        # Verify no progress_callback for small files
        call_kwargs = client.send_file.call_args[1]
        assert call_kwargs["progress_callback"] is None

    @patch("tg_cli.send.get_client")
    def test_send_file_with_message_sends_both(
        self, mock_get_client: MagicMock, tmp_config: Path, tmp_path: Path
    ) -> None:
        """When --message and --file are combined, send message first then file."""
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.send_message = AsyncMock(return_value=MagicMock(id=300))
        client.send_file = AsyncMock(return_value=MagicMock(id=301))
        mock_get_client.return_value = client

        test_file = tmp_path / "attachment.txt"
        test_file.write_text("file content")

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "send",
                "--chat",
                "@user",
                "--file",
                str(test_file),
                "-m",
                "See attached",
            ],
        )
        assert result.exit_code == 0
        assert "File sent" in result.output
        client.send_message.assert_called_once()
        client.send_file.assert_called_once()
