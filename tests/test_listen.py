"""Tests for tg_cli.listen module."""

import asyncio
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, call, patch

import click
import pytest
from click.testing import CliRunner

import tg_cli.listen as listen_module
from tg_cli.cli import main
from tg_cli.config import save_config
from tg_cli.model_client import ModelStreamError, ModelStreamEvent
from tg_cli.listen import (
    _assemble_claude_stream_response,
    _extract_claude_input,
    _extract_generated_image_paths,
    _extract_generated_image_path,
    _handle_session_control_command,
    _is_sender_allowed,
    _resolve_event_chat_target,
    _resolve_generated_image_path,
    _resolve_sender_id_for_allowlist,
    _format_media_info,
    _format_message,
    _format_transcript_content,
    _get_channel_session_history,
    _get_channel_session_key,
    _get_typing_indicator_enabled,
    _get_typing_indicator_interval_seconds,
    _append_transcript_entry,
    _get_transcript_path,
    _split_transcript_entries,
    CLAUDE_STREAM_PLACEHOLDER,
    _edit_stream_reply_with_retries,
    _run_claude_and_reply,
    _message_to_dict,
    _parse_session_control_command,
    _parse_allowed_sender_ids,
    _run_claude_command,
    _is_image_text_request,
    _is_vision_model_unavailable,
    SESSION_RESET_SUCCESS_MESSAGE,
    SESSION_COMMAND_UNKNOWN_MESSAGE,
)


@pytest.fixture(autouse=True)
def seed_required_config(tmp_config: Path) -> None:
    save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": "@seed-chat"})


@pytest.fixture(autouse=True)
def clear_session_state() -> None:
    """Reset in-memory session state between tests."""
    listen_module._CLAUDE_SESSIONS.clear()
    listen_module._CONVERSATION_SESSIONS.clear()
    listen_module._ACTIVE_SCOPE_SESSIONS.clear()
    listen_module._KNOWN_SCOPE_SESSIONS.clear()


class TestFormatMessage:
    """Tests for the _format_message helper."""

    def _make_event(
        self,
        text: str = "hello",
        sender_name: str = "Alice",
        dt: datetime | None = None,
    ) -> MagicMock:
        event = MagicMock()
        event.message.date = dt or datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        event.message.text = text
        event.message.media = None
        event.message.sender_id = 123
        sender = MagicMock()
        sender.first_name = sender_name
        sender.last_name = None
        event.message.sender = sender
        return event

    def test_basic_format(self) -> None:
        event = self._make_event()
        result = _format_message(event)
        assert "[2025-01-15 12:00:00]" in result
        assert "<Alice>" in result
        assert "hello" in result

    def test_no_sender(self) -> None:
        event = self._make_event()
        event.message.sender = None
        event.message.sender_id = 999
        result = _format_message(event)
        assert "999" in result

    def test_no_date_uses_fallback(self) -> None:
        event = self._make_event()
        event.message.date = None
        result = _format_message(event)
        assert "[" in result  # Still has timestamp brackets

    def test_full_name_with_last_name(self) -> None:
        event = self._make_event()
        event.message.sender.first_name = "Alice"
        event.message.sender.last_name = "Smith"
        result = _format_message(event)
        assert "<Alice Smith>" in result


class TestMessageToDict:
    """Tests for the _message_to_dict helper."""

    def test_returns_all_fields(self) -> None:
        event = MagicMock()
        event.message.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        event.message.text = "test message"
        event.message.media = None
        event.message.sender_id = 456
        event.message.id = 789
        sender = MagicMock()
        sender.first_name = "Bob"
        sender.last_name = "Smith"
        event.message.sender = sender

        result = _message_to_dict(event)
        assert result["sender_name"] == "Bob Smith"
        assert result["message_id"] == 789
        assert result["text"] == "test message"
        assert result["has_media"] is False
        assert "2025-06-01" in str(result["timestamp"])

    def test_has_media_flag(self) -> None:
        event = MagicMock()
        event.message.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        event.message.text = ""
        event.message.media = MagicMock()  # Non-None = has media
        event.message.sender_id = 100
        event.message.id = 200
        event.message.sender = None

        result = _message_to_dict(event)
        assert result["has_media"] is True

    def test_no_sender_uses_id(self) -> None:
        event = MagicMock()
        event.message.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        event.message.text = "hello"
        event.message.media = None
        event.message.sender_id = 42
        event.message.id = 1
        event.message.sender = None

        result = _message_to_dict(event)
        assert result["sender_name"] == "42"
        assert result["sender_id"] == 42


class TestClaudeForwarding:
    """Tests for Claude forwarding helpers."""

    def test_assemble_claude_stream_response_concatenates_chunks(self) -> None:
        stream = [
            ModelStreamEvent("chunk", "stream "),
            ModelStreamEvent("chunk", "assembly"),
            ModelStreamEvent("completion", "stream assembly"),
        ]

        assembled = _assemble_claude_stream_response(stream)

        assert assembled == "stream assembly"

    def test_assemble_claude_stream_response_calls_chunk_and_completion_callbacks(
        self,
    ) -> None:
        observed_chunks: list[str] = []
        completion_texts: list[str] = []

        stream = [
            ModelStreamEvent("chunk", "Hello, "),
            ModelStreamEvent("chunk", "world!"),
            ModelStreamEvent("completion", "Hello, world!"),
        ]

        assembled = _assemble_claude_stream_response(
            stream,
            on_chunk=lambda chunk: observed_chunks.append(chunk),
            on_completion=lambda text: completion_texts.append(text),
        )

        assert assembled == "Hello, world!"
        assert observed_chunks == ["Hello, ", "world!"]
        assert completion_texts == ["Hello, world!"]

    def test_assemble_claude_stream_response_raises_without_completion(self) -> None:
        stream = [ModelStreamEvent("chunk", "only chunks")]
        with pytest.raises(ModelStreamError, match="stream ended without completion"):
            _assemble_claude_stream_response(stream)

    def test_extract_claude_input_allows_outgoing_messages(self) -> None:
        event = MagicMock()
        event.message.out = True
        event.message.id = 1
        event.message.media = None
        event.message.text = "hello"

        claude_input, reason = _extract_claude_input(event)
        assert claude_input == "hello"
        assert reason is None

    def test_extract_claude_input_allows_media_messages(self) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 2
        event.message.media = MagicMock()
        event.message.media.photo = MagicMock()
        event.message.text = "media payload"

        claude_input, reason = _extract_claude_input(event)
        assert claude_input == "media payload"
        assert reason is None

    def test_extract_claude_input_allows_image_documents(self) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 3
        event.message.media = MagicMock()
        event.message.media.photo = None
        event.message.media.document = MagicMock()
        event.message.media.document.mime_type = "image/png"
        event.message.text = "image doc payload"

        claude_input, reason = _extract_claude_input(event)
        assert claude_input == "image doc payload"
        assert reason is None

    def test_extract_claude_input_rejects_non_image_attachments(self) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 4
        event.message.media = MagicMock()
        event.message.media.photo = None
        event.message.media.document = MagicMock()
        event.message.media.document.mime_type = "application/pdf"
        event.message.text = "not image"

        claude_input, reason = _extract_claude_input(event)
        assert claude_input == ""
        assert reason == (
            "Unsupported attachment type. Claude supports only photos and image documents."
        )

    def test_extract_claude_input_processes_empty_messages(self) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 3
        event.message.media = None
        event.message.text = "   "

        claude_input, reason = _extract_claude_input(event)
        assert claude_input == "   "
        assert reason is None

    def test_extract_claude_input_returns_empty_string_when_text_is_none(self) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 4
        event.message.media = None
        event.message.text = None

        claude_input, reason = _extract_claude_input(event)
        assert claude_input == ""
        assert reason is None

    def test_extract_claude_input_returns_text(self) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 4
        event.message.media = None
        event.message.text = "hello claude"

        claude_input, reason = _extract_claude_input(event)
        assert claude_input == "hello claude"
        assert reason is None

    @pytest.mark.parametrize(
        ("message", "expected"),
        [
            ("Describe this image in detail.", True),
            ("What is in this photo?", True),
            ("Can you read this screenshot?", True),
            ("an image prompt", True),
            ("hello", False),
            ("just a normal update", False),
            ("", False),
        ],
    )
    def test_is_image_text_request(self, message: str, expected: bool) -> None:
        assert _is_image_text_request(message) is expected

    @pytest.mark.parametrize(
        ("message", "expected"),
        [
            ("I can’t see the image content here.", True),
            ("I can't see the image content here.", True),
            ("I cannot see the image content here.", True),
            ("Image detected correctly.", False),
        ],
    )
    def test_is_vision_model_unavailable(self, message: str, expected: bool) -> None:
        assert _is_vision_model_unavailable(message) is expected

    def test_extract_generated_image_path_reads_canonical_contract(self) -> None:
        output = (
            "Generated image complete.\n"
            "TG_CLI_GENERATED_IMAGE_PATH=/tmp/generated/reply.png\n"
            "Done."
        )
        assert _extract_generated_image_path(output) == "/tmp/generated/reply.png"

    def test_extract_generated_image_path_uses_last_marker_and_unquotes(self) -> None:
        output = (
            "TG_CLI_GENERATED_IMAGE_PATH=/tmp/first.png\n"
            "TG_CLI_GENERATED_IMAGE_PATH=\"/tmp/final image.png\""
        )
        assert _extract_generated_image_path(output) == "/tmp/final image.png"

    def test_extract_generated_image_paths_returns_all_markers_in_order(self) -> None:
        output = (
            "TG_CLI_GENERATED_IMAGE_PATH=/tmp/first.png\n"
            "TG_CLI_GENERATED_IMAGE_PATH=\"/tmp/second image.png\"\n"
            "TG_CLI_GENERATED_IMAGE_PATH=\n"
            "TG_CLI_GENERATED_IMAGE_PATH='  '\n"
            "TG_CLI_GENERATED_IMAGE_PATH=/tmp/third.png"
        )
        assert _extract_generated_image_paths(output) == [
            "/tmp/first.png",
            "/tmp/second image.png",
            "/tmp/third.png",
        ]

    def test_extract_generated_image_path_returns_none_without_marker(self) -> None:
        output = "No generated file metadata included in this response."
        assert _extract_generated_image_path(output) is None

    def test_resolve_generated_image_path_normalizes_relative_path(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        generated_dir = tmp_path / "generated"
        generated_dir.mkdir(parents=True, exist_ok=True)
        image_path = generated_dir / "reply.PNG"
        image_path.write_bytes(b"image")
        relative_path = image_path.relative_to(tmp_path)
        monkeypatch.chdir(tmp_path)

        resolved_path, error = _resolve_generated_image_path(str(relative_path))

        assert error is None
        assert resolved_path == str(image_path.resolve())

    def test_resolve_generated_image_path_allows_absolute_local_paths(
        self, tmp_path: Path
    ) -> None:
        image_path = tmp_path / "reply.jpg"
        image_path.write_bytes(b"image")

        resolved_path, error = _resolve_generated_image_path(str(image_path))

        assert error is None
        assert resolved_path == str(image_path.resolve())

    def test_resolve_generated_image_path_rejects_missing_files(self, tmp_path: Path) -> None:
        missing_path = tmp_path / "missing.png"

        resolved_path, error = _resolve_generated_image_path(str(missing_path))

        assert resolved_path is None
        assert error is not None
        assert "Generated image file not found:" in error

    def test_resolve_generated_image_path_rejects_unreadable_files(
        self, tmp_path: Path
    ) -> None:
        image_path = tmp_path / "reply.png"
        image_path.write_bytes(b"image")

        with patch("tg_cli.listen.os.access", return_value=False):
            resolved_path, error = _resolve_generated_image_path(str(image_path))

        assert resolved_path is None
        assert error is not None
        assert "Generated image file is not readable:" in error

    def test_resolve_generated_image_path_rejects_unsupported_file_types(
        self, tmp_path: Path
    ) -> None:
        text_path = tmp_path / "reply.txt"
        text_path.write_text("not an image", encoding="utf-8")

        resolved_path, error = _resolve_generated_image_path(str(text_path))

        assert resolved_path is None
        assert error is not None
        assert "Unsupported generated image file type '.txt'" in error

    def test_resolve_generated_image_path_rejects_directories(self, tmp_path: Path) -> None:
        directory = tmp_path / "images"
        directory.mkdir(parents=True, exist_ok=True)

        resolved_path, error = _resolve_generated_image_path(str(directory))

        assert resolved_path is None
        assert error is not None
        assert "Generated image path is not a file:" in error

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_uses_positional_arg(self, mock_run: MagicMock) -> None:
        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            Path(command[3]).write_text("done", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        mock_run.side_effect = _mocked_claude_run

        with patch("tg_cli.listen._get_claude_timeout", return_value=4):
            output = _run_claude_command('do something "unsafe; rm -rf /"')

        mock_run.assert_called_once()
        called_command = mock_run.call_args.args[0]
        assert called_command[:3] == ["claude", "exec", "--output-last-message"]
        assert called_command[4] == "--json"
        assert called_command[-1] == 'do something "unsafe; rm -rf /"'
        assert output == "done"
        mock_run.assert_called_once_with(
            called_command,
            capture_output=True,
            text=True,
            check=False,
            timeout=4,
        )

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_appends_attachment_path(self, mock_run: MagicMock) -> None:
        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            Path(command[3]).write_text("done", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        mock_run.side_effect = _mocked_claude_run

        with patch("tg_cli.listen._get_claude_timeout", return_value=4):
            output = _run_claude_command(
                "caption with image",
                attachment_path="/tmp/image.png",
            )

        mock_run.assert_called_once()
        called_command = mock_run.call_args.args[0]
        assert called_command[4] == "--json"
        assert called_command[-3] == "caption with image"
        assert called_command[-2] == "--image"
        assert called_command[-1] == "/tmp/image.png"
        assert output == "done"

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_appends_image_flag_for_image_only_input(
        self, mock_run: MagicMock
    ) -> None:
        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            Path(command[3]).write_text("done", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        mock_run.side_effect = _mocked_claude_run

        with patch("tg_cli.listen._get_claude_timeout", return_value=4):
            output = _run_claude_command(attachment_path="/tmp/image.png")

        mock_run.assert_called_once()
        called_command = mock_run.call_args.args[0]
        assert called_command[4] == "--json"
        assert called_command[-2] == "--image"
        assert called_command[-1] == "/tmp/image.png"
        assert output == "done"

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_reuses_session_per_channel(
        self, mock_run: MagicMock
    ) -> None:
        session_key = "channel-xyz"

        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            Path(command[3]).write_text("done", encoding="utf-8")
            if "resume" in command:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(
                command,
                0,
                stdout='{"type":"thread.started","thread_id":"thread-' + session_key + '"}',
                stderr="",
            )

        mock_run.side_effect = _mocked_claude_run
        listen_module._CLAUDE_SESSIONS.clear()

        first = _run_claude_command("one", session_key)
        second = _run_claude_command("two", session_key)

        assert first == "done"
        assert second == "done"
        assert len(mock_run.call_args_list) == 2
        first_command = mock_run.call_args_list[0].args[0]
        second_command = mock_run.call_args_list[1].args[0]
        assert first_command[4] == "--json"
        assert "resume" not in first_command
        assert "resume" in second_command
        assert second_command[5] == "resume"
        assert second_command[6] == f"thread-{session_key}"

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_resets_stale_resume_session_and_retries(
        self, mock_run: MagicMock
    ) -> None:
        session_key = "channel-stale"
        listen_module._CLAUDE_SESSIONS[session_key] = "thread-old"

        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            if "resume" in command:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    stdout="",
                    stderr="state db missing rollout path for thread thread-old",
                )

            Path(command[3]).write_text("done", encoding="utf-8")
            return subprocess.CompletedProcess(
                command,
                0,
                stdout='{"type":"thread.started","thread_id":"thread-new"}',
                stderr="",
            )

        mock_run.side_effect = _mocked_claude_run

        output = _run_claude_command("hello", session_key)

        assert output == "done"
        assert mock_run.call_count == 2
        first_command = mock_run.call_args_list[0].args[0]
        second_command = mock_run.call_args_list[1].args[0]
        assert "resume" in first_command
        assert "resume" not in second_command
        assert listen_module._CLAUDE_SESSIONS[session_key] == "thread-new"

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_resets_resume_session_when_last_agent_message_missing(
        self, mock_run: MagicMock
    ) -> None:
        session_key = "channel-missing-last-message"
        listen_module._CLAUDE_SESSIONS[session_key] = "thread-old"

        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            if "resume" in command:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    stdout="",
                    stderr="Warning: no last agent message; wrote empty content to /tmp/out.txt",
                )

            Path(command[3]).write_text("done", encoding="utf-8")
            return subprocess.CompletedProcess(
                command,
                0,
                stdout='{"type":"thread.started","thread_id":"thread-new"}',
                stderr="",
            )

        mock_run.side_effect = _mocked_claude_run

        output = _run_claude_command("hello", session_key)

        assert output == "done"
        assert mock_run.call_count == 2
        first_command = mock_run.call_args_list[0].args[0]
        second_command = mock_run.call_args_list[1].args[0]
        assert "resume" in first_command
        assert "resume" not in second_command
        assert listen_module._CLAUDE_SESSIONS[session_key] == "thread-new"

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_resets_resume_session_on_missing_last_agent_message_code(
        self, mock_run: MagicMock
    ) -> None:
        session_key = "channel-missing-last-agent-error-code"
        listen_module._CLAUDE_SESSIONS[session_key] = "thread-old"

        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            if "resume" in command:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    stdout="",
                    stderr="error category=missing-last-agent-message",
                )

            Path(command[3]).write_text("done", encoding="utf-8")
            return subprocess.CompletedProcess(
                command,
                0,
                stdout='{"type":"thread.started","thread_id":"thread-new"}',
                stderr="",
            )

        mock_run.side_effect = _mocked_claude_run

        output = _run_claude_command("hello", session_key)

        assert output == "done"
        assert mock_run.call_count == 2
        first_command = mock_run.call_args_list[0].args[0]
        second_command = mock_run.call_args_list[1].args[0]
        assert "resume" in first_command
        assert "resume" not in second_command
        assert listen_module._CLAUDE_SESSIONS[session_key] == "thread-new"

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_persists_scope_session_and_reuses_after_cache_clear(
        self,
        mock_run: MagicMock,
        tmp_path: Path,
    ) -> None:
        session_key = "channel-persisted"

        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            Path(command[3]).write_text("done", encoding="utf-8")
            if "resume" in command:
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(
                command,
                0,
                stdout='{"type":"thread.started","thread_id":"thread-persisted"}',
                stderr="",
            )

        mock_run.side_effect = _mocked_claude_run
        listen_module._CLAUDE_SESSIONS.clear()
        storage_dir = tmp_path / "sessions"
        session_file: Path

        with patch("tg_cli.listen._get_session_storage_dir", return_value=storage_dir):
            first = _run_claude_command("one", session_key)
            listen_module._CLAUDE_SESSIONS.clear()
            second = _run_claude_command("two", session_key)
            session_file = listen_module._scope_session_file_path(session_key)

        assert first == "done"
        assert second == "done"
        assert mock_run.call_count == 2
        second_command = mock_run.call_args_list[1].args[0]
        assert second_command[5] == "resume"
        assert second_command[6] == "thread-persisted"

        payload = json.loads(session_file.read_text(encoding="utf-8"))
        assert payload["claude_thread_id"] == "thread-persisted"

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_persists_separate_files_per_scope(
        self,
        mock_run: MagicMock,
        tmp_path: Path,
    ) -> None:
        def _mocked_claude_run(
            command: list[str],
            **kwargs: object,
        ) -> subprocess.CompletedProcess[str]:
            Path(command[3]).write_text("done", encoding="utf-8")
            if command[-1] == "alpha":
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout='{"type":"thread.started","thread_id":"thread-alpha"}',
                    stderr="",
                )
            return subprocess.CompletedProcess(
                command,
                0,
                stdout='{"type":"thread.started","thread_id":"thread-beta"}',
                stderr="",
            )

        mock_run.side_effect = _mocked_claude_run
        storage_dir = tmp_path / "sessions"

        with patch("tg_cli.listen._get_session_storage_dir", return_value=storage_dir):
            _run_claude_command("alpha", "scope-alpha")
            _run_claude_command("beta", "scope-beta")

            alpha_path = listen_module._scope_session_file_path("scope-alpha")
            beta_path = listen_module._scope_session_file_path("scope-beta")

        assert alpha_path != beta_path
        assert alpha_path.exists()
        assert beta_path.exists()
        alpha_payload = json.loads(alpha_path.read_text(encoding="utf-8"))
        beta_payload = json.loads(beta_path.read_text(encoding="utf-8"))
        assert alpha_payload["claude_thread_id"] == "thread-alpha"
        assert beta_payload["claude_thread_id"] == "thread-beta"

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_raises_controlled_error_on_session_storage_read_failure(
        self,
        mock_run: MagicMock,
        tmp_path: Path,
    ) -> None:
        session_key = "scope-bad-json"
        storage_dir = tmp_path / "sessions"
        with patch("tg_cli.listen._get_session_storage_dir", return_value=storage_dir):
            session_file = listen_module._scope_session_file_path(session_key)
            session_file.parent.mkdir(parents=True, exist_ok=True)
            session_file.write_text("{bad json", encoding="utf-8")
            with pytest.raises(RuntimeError, match="Session storage read failed for scope"):
                _run_claude_command("hello", session_key)

        mock_run.assert_not_called()

    def test_get_channel_session_key_uses_chat_and_sender_scope(self) -> None:
        event = MagicMock()
        event.message.chat_id = 123456
        event.message.sender_id = 77
        event.message.post = False
        assert (
            _get_channel_session_key("fallback", event)
            == "channel:123456:sender:77"
        )

    def test_get_channel_session_key_falls_back_to_chat_argument_with_unknown_sender(
        self,
    ) -> None:
        event = MagicMock()
        event.message.chat_id = None
        event.message.sender_id = None
        event.message.post = False
        assert (
            _get_channel_session_key("fallback", event)
            == "channel:fallback:sender:unknown"
        )

    def test_get_channel_session_key_uses_chat_id_for_channel_posts_without_sender(
        self,
    ) -> None:
        event = MagicMock()
        event.message.chat_id = -100222
        event.message.sender_id = None
        event.message.post = True
        assert (
            _get_channel_session_key("fallback", event)
            == "channel:-100222:sender:-100222"
        )

    def test_run_claude_and_reply_stores_ordered_channel_turns(self, tmp_config: Path) -> None:
        channel_a_event = MagicMock()
        channel_a_event.update_id = 100
        channel_a_event.message.out = False
        channel_a_event.message.id = 10
        channel_a_event.message.media = None
        channel_a_event.message.text = "first message"
        channel_a_event.message.chat_id = 111

        channel_b_event = MagicMock()
        channel_b_event.update_id = 200
        channel_b_event.message.out = False
        channel_b_event.message.id = 20
        channel_b_event.message.media = None
        channel_b_event.message.text = "second message"
        channel_b_event.message.chat_id = 222

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        listen_module._CONVERSATION_SESSIONS.clear()
        with (
            patch("tg_cli.listen._run_claude_command", return_value="done"),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@chat", channel_a_event))
            asyncio.run(_run_claude_and_reply(client, "@chat", channel_b_event))

        channel_a_key = _get_channel_session_key("@chat", channel_a_event)
        channel_b_key = _get_channel_session_key("@chat", channel_b_event)

        channel_a_history = _get_channel_session_history(channel_a_key)
        channel_b_history = _get_channel_session_history(channel_b_key)

        assert len(channel_a_history) == 2
        assert len(channel_b_history) == 2
        assert [turn["role"] for turn in channel_a_history] == ["user", "assistant"]
        assert [turn["role"] for turn in channel_b_history] == ["user", "assistant"]
        assert channel_a_history[0]["content"] == "first message"
        assert channel_a_history[0]["source_message_id"] == "10"
        assert channel_b_history[0]["content"] == "second message"
        assert channel_b_history[0]["source_message_id"] == "20"
        assert channel_a_history[0]["timestamp"] != ""
        assert channel_a_history[1]["content"] == "done"
        assert channel_b_history[1]["content"] == "done"

    def test_run_claude_and_reply_reuses_same_channel_session(self, tmp_config: Path) -> None:
        first_event = MagicMock()
        first_event.update_id = 300
        first_event.message.out = False
        first_event.message.id = 30
        first_event.message.media = None
        first_event.message.text = "first channel message"
        first_event.message.chat_id = 333

        second_event = MagicMock()
        second_event.update_id = 301
        second_event.message.out = False
        second_event.message.id = 31
        second_event.message.media = None
        second_event.message.text = "second channel message"
        second_event.message.chat_id = 333

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        listen_module._CONVERSATION_SESSIONS.clear()
        with (
            patch("tg_cli.listen._run_claude_command", return_value="ok"),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@chat", first_event))
            asyncio.run(_run_claude_and_reply(client, "@chat", second_event))

        session_key = _get_channel_session_key("@chat", first_event)
        history = _get_channel_session_history(session_key)
        assert len(history) == 4
        assert history[0]["content"] == "first channel message"
        assert history[1]["content"] == "ok"
        assert history[2]["content"] == "second channel message"
        assert history[3]["content"] == "ok"

    def test_run_claude_and_reply_isolates_sessions_by_sender_in_same_chat(
        self, tmp_config: Path
    ) -> None:
        sender_a_event = MagicMock()
        sender_a_event.update_id = 400
        sender_a_event.message.out = False
        sender_a_event.message.id = 40
        sender_a_event.message.media = None
        sender_a_event.message.text = "sender a"
        sender_a_event.message.chat_id = 444
        sender_a_event.message.sender_id = 1001
        sender_a_event.message.post = False

        sender_b_event = MagicMock()
        sender_b_event.update_id = 401
        sender_b_event.message.out = False
        sender_b_event.message.id = 41
        sender_b_event.message.media = None
        sender_b_event.message.text = "sender b"
        sender_b_event.message.chat_id = 444
        sender_b_event.message.sender_id = 1002
        sender_b_event.message.post = False

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        listen_module._CONVERSATION_SESSIONS.clear()
        with (
            patch("tg_cli.listen._run_claude_command", return_value="ok"),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@chat", sender_a_event))
            asyncio.run(_run_claude_and_reply(client, "@chat", sender_b_event))

        sender_a_key = _get_channel_session_key("@chat", sender_a_event)
        sender_b_key = _get_channel_session_key("@chat", sender_b_event)
        assert sender_a_key != sender_b_key

        sender_a_history = _get_channel_session_history(sender_a_key)
        sender_b_history = _get_channel_session_history(sender_b_key)

        assert [turn["content"] for turn in sender_a_history] == ["sender a", "ok"]
        assert [turn["content"] for turn in sender_b_history] == ["sender b", "ok"]

    def test_conversation_turns_trim_oldest_non_system_turns(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.chat_id = 555
        session_key = _get_channel_session_key("@chat", event)
        listen_module._CONVERSATION_SESSIONS.clear()

        with patch("tg_cli.listen._get_conversation_turn_window", return_value=3):
            _append_channel_turn = listen_module._append_channel_turn
            _append_channel_turn(session_key, "user", "u1", "1")
            _append_channel_turn(session_key, "assistant", "a1", "2")
            _append_channel_turn(session_key, "system", "system-note", "system-msg")
            _append_channel_turn(session_key, "user", "u2", "3")
            _append_channel_turn(session_key, "assistant", "a2", "4")
            _append_channel_turn(session_key, "user", "u3", "5")

        history = _get_channel_session_history(session_key)
        assert [turn["role"] for turn in history] == ["system", "user", "assistant", "user"]
        assert history[0]["content"] == "system-note"
        assert history[1]["content"] == "u2"
        assert history[2]["content"] == "a2"
        assert history[3]["content"] == "u3"

    def test_transcript_path_targets_channel_file(self) -> None:
        event = MagicMock()
        event.message.chat_id = 987
        path = _get_transcript_path("@chat", event)
        assert path == Path("transcripts") / "channel-987.md"

    def test_append_transcript_entry_creates_directory_and_appends(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        event = MagicMock()
        event.message.chat_id = 987

        _append_transcript_entry(123, event, "user", "Hello transcript", 11)

        transcript_path = tmp_path / "transcripts" / "channel-987.md"
        assert transcript_path.exists()
        assert transcript_path.parent.is_dir()
        contents = transcript_path.read_text(encoding="utf-8")
        assert "timestamp_utc:" in contents
        assert "role: user" in contents
        assert "channel_id: 987" in contents
        assert "Hello transcript" in contents
        assert "message_id: 11" in contents
        parsed_entries = _split_transcript_entries(contents)
        assert len(parsed_entries) == 1
        assert parsed_entries[0].startswith("timestamp_utc:")

    def test_append_transcript_entry_redacts_transcript_secrets(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        event = MagicMock()
        event.message.chat_id = 987

        _append_transcript_entry(
            123,
            event,
            "user",
            "my api-key=abcdef123456789 and sk-openai12345678901234567890.",
            11,
        )

        transcript_path = tmp_path / "transcripts" / "channel-987.md"
        contents = transcript_path.read_text(encoding="utf-8")
        assert "REDACTED\\_SECRET" in contents
        assert "my api-key" not in contents
        assert "sk-openai12345678901234567890" not in contents

    def test_append_transcript_entry_escapes_markdown_controls(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        event = MagicMock()
        event.message.chat_id = 987

        _append_transcript_entry(
            123,
            event,
            "user",
            "control *bold* and _italics_ and `code` with [link](x) > quote",
            11,
        )

        transcript_path = tmp_path / "transcripts" / "channel-987.md"
        contents = transcript_path.read_text(encoding="utf-8")
        assert "\\*bold\\*" in contents
        assert "\\_italics\\_" in contents
        assert "\\`code\\`" in contents
        assert "\\[link\\]\\(x\\)" in contents
        assert "\\> quote" in contents

    def test_append_transcript_entry_appends_without_overwriting(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        event = MagicMock()
        event.message.chat_id = 987
        transcript_path = tmp_path / "transcripts" / "channel-987.md"
        transcript_path.parent.mkdir(parents=True, exist_ok=True)
        transcript_path.write_text("existing transcript line\n", encoding="utf-8")

        _append_transcript_entry(123, event, "user", "first", 1)
        _append_transcript_entry(123, event, "assistant", "second", 2)

        contents = transcript_path.read_text(encoding="utf-8")
        assert contents.startswith("existing transcript line\n")
        assert "existing transcript line" in contents
        assert contents.count("existing transcript line") == 1
        assert contents.count("TG-CLI-TRANSCRIPT-ENTRY-SEPARATOR") == 2
        assert "first" in contents
        assert "second" in contents

    def test_transcript_entries_are_split_via_stable_separator(self) -> None:
        transcript_contents = (
            "timestamp_utc: 2025-01-01T00:00:00+00:00\n"
            "role: user\n"
            "channel_id: 987\n"
            "message_id: 11\n"
            "content: |\n"
            "  first message\n"
            "<!-- TG-CLI-TRANSCRIPT-ENTRY-SEPARATOR -->\n"
            "timestamp_utc: 2025-01-01T00:00:01+00:00\n"
            "role: assistant\n"
            "channel_id: 987\n"
            "message_id: 12\n"
            "content: |\n"
            "  second message\n"
            "<!-- TG-CLI-TRANSCRIPT-ENTRY-SEPARATOR -->\n"
        )

        entries = _split_transcript_entries(transcript_contents)

        assert len(entries) == 2
        assert "timestamp_utc: 2025-01-01T00:00:00+00:00" in entries[0]
        assert "timestamp_utc: 2025-01-01T00:00:01+00:00" in entries[1]

    def test_format_transcript_content_indents_lines_for_markdown_block(self) -> None:
        assert _format_transcript_content("a\nline") == "  a\n  line"

    def test_run_claude_and_reply_appends_user_and_assistant_transcript_entries(
        self,
        tmp_config: Path,
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 88
        event.message.media = None
        event.message.text = "hello"
        event.message.chat_id = 999

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value="done"),
            patch("tg_cli.listen._append_transcript_entry") as append_transcript,
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@chat", event))

        assert append_transcript.call_count == 2
        assert append_transcript.call_args_list[0].args[2] == "user"
        assert append_transcript.call_args_list[1].args[2] == "assistant"

    def test_run_claude_and_reply_includes_turn_history_in_model_request(
        self,
        tmp_config: Path,
    ) -> None:
        current_event = MagicMock()
        current_event.update_id = 1
        current_event.message.out = False
        current_event.message.id = 50
        current_event.message.media = None
        current_event.message.text = "latest question"
        current_event.message.chat_id = 777
        key = _get_channel_session_key("@chat", current_event)

        listen_module._CONVERSATION_SESSIONS.clear()
        listen_module._append_channel_turn(key, "user", "previous question", "40")
        listen_module._append_channel_turn(key, "assistant", "previous response", "41")

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value="done") as mock_run,
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@chat", current_event))

        called_prompt = mock_run.call_args.args[0]
        assert "User: previous question" in called_prompt
        assert "Assistant: previous response" in called_prompt
        assert "User: latest question" in called_prompt

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_raises_on_non_zero_exit(
        self, mock_run: MagicMock
    ) -> None:
        mock_result = MagicMock()
        mock_result.returncode = 2
        mock_result.stdout = "ok"
        mock_result.stderr = "bad input"
        mock_run.return_value = mock_result

        with pytest.raises(RuntimeError, match="Claude exited with code 2: bad input"):
            _run_claude_command("hello")

    @patch("tg_cli.listen.subprocess.run")
    def test_run_claude_command_raises_on_timeout(
        self, mock_run: MagicMock
    ) -> None:
        mock_run.side_effect = subprocess.TimeoutExpired(["claude", "hello"], timeout=4)

        with pytest.raises(RuntimeError, match="Claude command timed out after 1200s"):
            _run_claude_command("hello")

    def test_claude_reply_is_printed_and_sent(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 10
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value="done"),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_echo.assert_any_call("done")
        assert client.send_message.await_count == 1
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 10
        assert client.edit_message.await_count == 1
        assert client.edit_message.await_args_list[0].args == ("@user", ANY, "done")

    def test_claude_reply_without_generated_image_marker_stays_text_only(
        self, tmp_config: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 10
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()
        client.send_file = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value="plain text response"),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        echoed_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert not any(
            line.startswith("generated_image_contract_detected") for line in echoed_lines
        )
        assert client.send_message.await_count == 1
        assert client.edit_message.await_count == 1
        client.send_file.assert_not_awaited()

    @pytest.mark.parametrize(
        ("chat_target", "event_chat_id"),
        [
            ("@user", 101),
            (-444333, -444333),
            (-100999888777, -100999888777),
        ],
    )
    def test_claude_reply_with_generated_image_contract_sends_image_only_attachment(
        self,
        chat_target: str | int,
        event_chat_id: int,
        tmp_config: Path,
        tmp_path: Path,
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 11
        event.message.chat_id = event_chat_id
        event.message.text = "render image"
        generated_image = tmp_path / "generated.png"
        generated_image.write_bytes(b"image")
        response = (
            "Generated image complete.\n"
            f"TG_CLI_GENERATED_IMAGE_PATH={generated_image}\n"
            "Done."
        )

        client = MagicMock()
        stream_message = MagicMock()
        stream_message.id = 501
        client.send_message = AsyncMock(return_value=stream_message)
        client.edit_message = AsyncMock()
        attachment_message = MagicMock()
        attachment_message.id = 777
        client.send_file = AsyncMock(return_value=attachment_message)
        client.delete_messages = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value=response),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, chat_target, event))

        echoed_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert any(
            line.startswith("generated_image_contract_detected")
            and "source_message_id=11" in line
            and "reply_to_message_id=11" in line
            for line in echoed_lines
        )
        assert any(
            line.startswith("generated_image_send_success")
            and f"channel={chat_target}" in line
            and "source_message_id=11" in line
            and "reply_to_message_id=11" in line
            and "attachment_message_id=777" in line
            for line in echoed_lines
        )
        client.send_message.assert_awaited_once_with(
            chat_target,
            CLAUDE_STREAM_PLACEHOLDER,
            reply_to=11,
        )
        client.send_file.assert_awaited_once_with(
            chat_target,
            str(generated_image.resolve()),
            caption=None,
            reply_to=11,
        )
        client.delete_messages.assert_awaited_once_with(chat_target, [501])
        assert client.edit_message.await_count == 1

    def test_claude_reply_with_multiple_generated_image_contracts_sends_all_attachments(
        self,
        tmp_config: Path,
        tmp_path: Path,
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 18
        event.message.chat_id = 180
        event.message.text = "render all images"

        generated_first = tmp_path / "first.png"
        generated_second = tmp_path / "second.png"
        generated_first.write_bytes(b"image-one")
        generated_second.write_bytes(b"image-two")
        response = (
            "Generated images complete.\n"
            f"TG_CLI_GENERATED_IMAGE_PATH={generated_first}\n"
            f"TG_CLI_GENERATED_IMAGE_PATH={generated_second}\n"
            "Done."
        )

        client = MagicMock()
        stream_message = MagicMock()
        stream_message.id = 518
        client.send_message = AsyncMock(return_value=stream_message)
        client.edit_message = AsyncMock()
        first_attachment = MagicMock()
        first_attachment.id = 1001
        second_attachment = MagicMock()
        second_attachment.id = 1002
        client.send_file = AsyncMock(return_value=[first_attachment, second_attachment])
        client.delete_messages = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value=response),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_file.await_count == 1
        assert client.send_file.await_args_list[0] == call(
            "@user",
            [str(generated_first.resolve()), str(generated_second.resolve())],
            caption=None,
            reply_to=18,
        )
        client.delete_messages.assert_awaited_once_with("@user", [518])
        assert client.edit_message.await_count == 1

    def test_claude_reply_groups_generated_image_contracts_in_chunks_of_ten(
        self,
        tmp_config: Path,
        tmp_path: Path,
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 19
        event.message.chat_id = 190
        event.message.text = "render lots of images"

        generated_images: list[Path] = []
        response_lines = ["Generated images complete."]
        for index in range(11):
            image_path = tmp_path / f"generated-{index:02d}.png"
            image_path.write_bytes(f"image-{index}".encode("utf-8"))
            generated_images.append(image_path)
            response_lines.append(f"TG_CLI_GENERATED_IMAGE_PATH={image_path}")
        response_lines.append("Done.")
        response = "\n".join(response_lines)

        client = MagicMock()
        stream_message = MagicMock()
        stream_message.id = 519
        client.send_message = AsyncMock(return_value=stream_message)
        client.edit_message = AsyncMock()
        first_group_messages = []
        for index in range(10):
            message = MagicMock()
            message.id = 2000 + index
            first_group_messages.append(message)
        second_group_message = MagicMock()
        second_group_message.id = 2011
        client.send_file = AsyncMock(
            side_effect=[first_group_messages, second_group_message]
        )
        client.delete_messages = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value=response),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_file.await_count == 2
        assert client.send_file.await_args_list[0] == call(
            "@user",
            [str(path.resolve()) for path in generated_images[:10]],
            caption=None,
            reply_to=19,
        )
        assert client.send_file.await_args_list[1] == call(
            "@user",
            str(generated_images[10].resolve()),
            caption=None,
            reply_to=19,
        )
        client.delete_messages.assert_awaited_once_with("@user", [519])
        assert client.edit_message.await_count == 1

    def test_claude_reply_reports_invalid_generated_image_path(
        self, tmp_config: Path, tmp_path: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 10
        event.message.text = "hello"
        missing_path = tmp_path / "does-not-exist.png"
        response = (
            "Generated image complete.\n"
            f"TG_CLI_GENERATED_IMAGE_PATH={missing_path}\n"
            "Done."
        )

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()
        client.send_file = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value=response),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        echoed_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert any(
            line.startswith("generated_image_contract_detected")
            and "validation_error=Generated image file not found:" in line
            for line in echoed_lines
        )
        assert any(
            line.startswith("generated_image_send_failure")
            and "error_class=ValidationError" in line
            and "reason=Generated image file not found:" in line
            for line in echoed_lines
        )
        assert any("Generated image file not found:" in line for line in echoed_lines)
        assert client.send_message.await_count == 2
        failure_message_call = client.send_message.await_args_list[1]
        assert (
            failure_message_call.args[1]
            == "Generated image could not be delivered because the file was not found."
        )
        assert failure_message_call.kwargs["reply_to"] == 10
        assert str(missing_path) not in failure_message_call.args[1]
        assert client.edit_message.await_count == 1
        client.send_file.assert_not_awaited()

    def test_claude_reply_reports_unreadable_generated_image_path(
        self,
        tmp_config: Path,
        tmp_path: Path,
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 13
        event.message.text = "hello"
        unreadable_path = tmp_path / "generated.png"
        unreadable_path.write_bytes(b"image")
        response = (
            "Generated image complete.\n"
            f"TG_CLI_GENERATED_IMAGE_PATH={unreadable_path}\n"
            "Done."
        )

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()
        client.send_file = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value=response),
            patch("tg_cli.listen.os.access", return_value=False),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 2
        failure_message_call = client.send_message.await_args_list[1]
        assert (
            failure_message_call.args[1]
            == "Generated image could not be delivered because the file is not readable."
        )
        assert failure_message_call.kwargs["reply_to"] == 13
        assert str(unreadable_path) not in failure_message_call.args[1]
        assert client.edit_message.await_count == 1
        client.send_file.assert_not_awaited()

    def test_claude_reply_reports_unsupported_generated_image_format(
        self,
        tmp_config: Path,
        tmp_path: Path,
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 14
        event.message.text = "hello"
        unsupported_path = tmp_path / "generated.tiff"
        unsupported_path.write_text("not-supported", encoding="utf-8")
        response = (
            "Generated image complete.\n"
            f"TG_CLI_GENERATED_IMAGE_PATH={unsupported_path}\n"
            "Done."
        )

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()
        client.send_file = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value=response),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 2
        failure_message_call = client.send_message.await_args_list[1]
        assert (
            failure_message_call.args[1]
            == "Generated image could not be delivered because the format is unsupported. "
            "Supported formats: .png, .jpg, .jpeg, .webp, .gif, .bmp."
        )
        assert failure_message_call.kwargs["reply_to"] == 14
        assert str(unsupported_path) not in failure_message_call.args[1]
        assert client.edit_message.await_count == 1
        client.send_file.assert_not_awaited()

    def test_claude_reply_logs_generated_image_send_failure_and_continues(
        self, tmp_config: Path, tmp_path: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 12
        event.message.text = "render image"
        generated_image = tmp_path / "generated.png"
        generated_image.write_bytes(b"image")
        response = (
            "Generated image complete.\n"
            f"TG_CLI_GENERATED_IMAGE_PATH={generated_image}\n"
            "Done."
        )

        client = MagicMock()
        stream_message = MagicMock()
        stream_message.id = 612
        client.send_message = AsyncMock(return_value=stream_message)
        client.edit_message = AsyncMock()
        client.send_file = AsyncMock(side_effect=RuntimeError("send permission denied"))
        client.delete_messages = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value=response),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        echoed_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert any(
            line.startswith("generated_image_send_failure")
            and "channel=@user" in line
            and "source_message_id=12" in line
            and "reply_to_message_id=12" in line
            and "error_class=RuntimeError" in line
            and "reason=send permission denied" in line
            for line in echoed_lines
        )
        assert any(
            "Failed to send generated image attachment: send permission denied" in line
            for line in echoed_lines
        )
        assert client.send_message.await_count == 2
        failure_message_call = client.send_message.await_args_list[1]
        assert (
            failure_message_call.args[1]
            == "Generated image could not be delivered. Please try again."
        )
        assert "send permission denied" not in failure_message_call.args[1]
        assert failure_message_call.kwargs["reply_to"] == 12
        assert client.edit_message.await_count == 1
        client.send_file.assert_awaited_once()
        client.delete_messages.assert_not_awaited()

    @pytest.mark.parametrize(
        ("chat_target", "event_chat_id"),
        [
            ("@direct-user", 101),
            (-1004567890123, -1004567890123),
        ],
    )
    def test_claude_reply_sends_stream_placeholder_before_model_invocation(
        self,
        tmp_config: Path,
        chat_target: str | int,
        event_chat_id: int,
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 15
        event.message.chat_id = event_chat_id
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command") as mock_run,
            patch("tg_cli.listen.click.echo"),
        ):
            mock_run.return_value = "done"
            asyncio.run(_run_claude_and_reply(client, chat_target, event))

        assert client.send_message.await_count == 1
        first_call = client.send_message.await_args_list[0]
        assert first_call.args == (chat_target, CLAUDE_STREAM_PLACEHOLDER)
        assert first_call.kwargs["reply_to"] == 15
        assert mock_run.call_count == 1
        assert client.edit_message.await_count == 1
        assert client.edit_message.await_args_list[0].args == (chat_target, ANY, "done")

    def test_claude_reply_placeholder_omits_reply_target_when_message_id_missing(
        self, tmp_config: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = None
        event.message.chat_id = 1001
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value="done"),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@direct-user", event))

        assert client.send_message.await_count == 1
        first_call = client.send_message.await_args_list[0]
        assert first_call.args == ("@direct-user", CLAUDE_STREAM_PLACEHOLDER)
        assert "reply_to" not in first_call.kwargs
        assert client.edit_message.await_count == 1

    def test_get_typing_indicator_enabled_invalid_value_logs_fallback(self) -> None:
        with (
            patch("tg_cli.listen.resolve_config_value", return_value="maybe"),
            patch("tg_cli.listen._emit_structured_log") as mock_log,
        ):
            assert _get_typing_indicator_enabled() is True

        mock_log.assert_called_once_with(
            "typing_indicator_config_fallback",
            key="typing_indicator_enabled",
            reason="invalid_boolean",
            configured_value="maybe",
            fallback_value=True,
        )

    def test_get_typing_indicator_enabled_missing_value_logs_fallback(self) -> None:
        with (
            patch("tg_cli.listen.resolve_config_value", return_value=None),
            patch("tg_cli.listen._emit_structured_log") as mock_log,
        ):
            assert _get_typing_indicator_enabled() is True

        mock_log.assert_called_once_with(
            "typing_indicator_config_fallback",
            key="typing_indicator_enabled",
            reason="missing",
            configured_value=None,
            fallback_value=True,
        )

    @pytest.mark.parametrize(
        ("configured_value", "expected_reason"),
        [
            ("oops", "invalid_number"),
            ("0", "non_positive"),
            (None, "missing"),
        ],
    )
    def test_get_typing_indicator_interval_invalid_or_missing_logs_fallback(
        self,
        configured_value: str | None,
        expected_reason: str,
    ) -> None:
        with (
            patch("tg_cli.listen.resolve_config_value", return_value=configured_value),
            patch("tg_cli.listen._emit_structured_log") as mock_log,
        ):
            assert _get_typing_indicator_interval_seconds() == 4.0

        mock_log.assert_called_once_with(
            "typing_indicator_config_fallback",
            key="typing_indicator_interval_seconds",
            reason=expected_reason,
            configured_value=0.0 if configured_value == "0" else configured_value,
            fallback_value=4.0,
        )

    def test_claude_reply_records_stream_reply_id(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 16
        event.message.text = "hello"

        client = MagicMock()
        stream_message = MagicMock()
        stream_message.id = "stream-id-16"
        final_message = AsyncMock()
        client.send_message = AsyncMock(side_effect=[stream_message, final_message])
        client.edit_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value="done"),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        status_lines = [call.args[0] for call in mock_echo.call_args_list]
        assert any("stream_reply_id=stream-id-16" in str(line) for line in status_lines)
        assert client.edit_message.await_count == 1

    def test_claude_reply_retries_once_and_replies_on_success(
        self, tmp_config: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 30
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._run_claude_command",
                side_effect=[RuntimeError("temporary issue"), "done"],
            ) as mock_run,
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_run.assert_has_calls(
            [call("User: hello", ANY, False), call("User: hello", ANY, False)]
        )
        assert mock_run.call_count == 2
        # 2 attempt calls: one failed + one success
        assert not any(
            "Claude error after retry" in str(line.args[0])
            for line in mock_echo.call_args_list
        )
        assert client.send_message.await_count == 1
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 30
        assert client.edit_message.await_count == 1
        assert client.edit_message.await_args_list[0].args == ("@user", ANY, "done")

    def test_claude_reply_updates_stream_reply_multiple_chunks(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 75
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "Hello "),
                        ModelStreamEvent("chunk", "streaming."),
                        ModelStreamEvent("completion", "Hello streaming."),
                    ]
                ),
            ),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 1
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 75
        assert client.edit_message.await_count == 2
        assert client.edit_message.await_args_list[0].args == (
            "@user",
            ANY,
            "Hello ",
        )
        assert client.edit_message.await_args_list[1].args == (
            "@user",
            ANY,
            "Hello streaming.",
        )

    def test_claude_reply_stream_edits_reuse_placeholder_message_and_stay_monotonic(
        self, tmp_config: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 76
        event.message.text = "hello"

        client = MagicMock()
        placeholder = MagicMock()
        placeholder.id = 7601
        client.send_message = AsyncMock(return_value=placeholder)
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "A"),
                        ModelStreamEvent("chunk", "B"),
                        ModelStreamEvent("chunk", "C"),
                        ModelStreamEvent("completion", "ABC"),
                    ]
                ),
            ),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 1
        assert client.edit_message.await_count == 3
        edit_calls = client.edit_message.await_args_list
        edited_message_ids = [call.args[1] for call in edit_calls]
        assert edited_message_ids == [7601, 7601, 7601]
        edited_texts = [call.args[2] for call in edit_calls]
        assert edited_texts == ["A", "AB", "ABC"]
        assert edited_texts[1].startswith(edited_texts[0])
        assert edited_texts[2].startswith(edited_texts[1])

    def test_claude_reply_uses_completion_text_as_final_canonical_reply(
        self, tmp_config: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 77
        event.message.text = "hello"

        client = MagicMock()
        placeholder = MagicMock()
        placeholder.id = 7701
        client.send_message = AsyncMock(return_value=placeholder)
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "draft"),
                        ModelStreamEvent("completion", "canonical final"),
                    ]
                ),
            ),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.edit_message.await_count == 2
        first_edit = client.edit_message.await_args_list[0]
        second_edit = client.edit_message.await_args_list[1]
        assert first_edit.args == ("@user", 7701, "draft")
        assert second_edit.args == ("@user", 7701, "canonical final")

    def test_run_claude_and_reply_logs_stream_start_chunk_end(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 88
        event.message.media = None
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "Hi "),
                        ModelStreamEvent("chunk", "there."),
                        ModelStreamEvent("completion", "Hi there."),
                    ]
                ),
            ),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        stream_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert any(
            "stream_start channel=@user source_message_id=88" in line
            for line in stream_lines
        )
        assert any(
            "stream_chunk channel=@user source_message_id=88" in line
            and "chunk_index=1" in line
            for line in stream_lines
        )
        assert any(
            "stream_chunk channel=@user source_message_id=88" in line
            and "chunk_index=2" in line
            for line in stream_lines
        )
        assert any(
            "stream_end channel=@user" in line
            and "source_message_id=88" in line
            and "status=success" in line
            for line in stream_lines
        )

    def test_edit_stream_reply_with_retries_logs_attempts_and_terminal_error_class(
        self, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.edit_message = AsyncMock(side_effect=[RuntimeError("limit"), RuntimeError("limit")])

        with (
            patch("tg_cli.listen._is_rate_limit_error", return_value=True),
            patch("tg_cli.listen.asyncio.sleep", new_callable=AsyncMock),
            patch("tg_cli.listen._emit_structured_log") as mock_log,
        ):
            result = asyncio.run(
                _edit_stream_reply_with_retries(
                    client=client,
                    chat="@user",
                    stream_reply_id="123",
                    text="hello",
                    min_interval_seconds=0,
                    max_retries=2,
                    base_backoff_seconds=0,
                    source_message_id="88",
                )
            )

        log_lines = [str(call.args[0]) for call in mock_log.call_args_list]
        assert any("stream_edit_attempt" in line for line in log_lines)
        assert any(
            call.args[0] == "stream_edit_terminal_error"
            and call.kwargs.get("terminal_error_class") == "RuntimeError"
            for call in mock_log.call_args_list
        )
        assert result is not None

    def test_edit_stream_reply_with_retries_honors_retry_limit_and_backoff(
        self, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.edit_message = AsyncMock(
            side_effect=[
                RuntimeError("rate limited"),
                RuntimeError("rate limited"),
                None,
            ]
        )

        mock_sleep = AsyncMock()
        with (
            patch("tg_cli.listen._is_rate_limit_error", return_value=True),
            patch("tg_cli.listen.asyncio.sleep", mock_sleep),
        ):
            result = asyncio.run(
                _edit_stream_reply_with_retries(
                    client=client,
                    chat="@user",
                    stream_reply_id="123",
                    text="hello",
                    min_interval_seconds=0,
                    max_retries=3,
                    base_backoff_seconds=0.75,
                    source_message_id="88",
                )
            )

        assert result is None
        assert client.edit_message.await_count == 3
        mock_sleep.assert_has_awaits([call(0.75), call(1.5)])

    def test_stream_response_emits_success_reliability_and_latency_logs(
        self, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.edit_message = AsyncMock()
        stream = iter(
            [
                ModelStreamEvent("chunk", "Hello"),
                ModelStreamEvent("completion", "Hello"),
            ]
        )

        with (
            patch("tg_cli.listen.time.perf_counter", side_effect=[10.0, 10.25, 10.5]),
            patch("tg_cli.listen._emit_structured_log") as mock_log,
        ):
            response, latest_edit, stream_edit_error = asyncio.run(
                listen_module._stream_claude_response_with_edits(
                    stream=stream,
                    client=client,
                    chat="@user",
                    stream_reply_id=123,
                    source_message_id=88,
                    request_start_time_seconds=9.8,
                )
            )

        assert response == "Hello"
        assert latest_edit == "Hello"
        assert stream_edit_error is None
        events = [call.args[0] for call in mock_log.call_args_list]
        assert "stream_start" in events
        assert "stream_first_chunk_latency" in events
        assert "stream_first_visible_update_latency" in events
        assert "stream_completion" in events
        assert "stream_success" in events
        assert any(
            call.args[0] == "stream_success"
            and call.kwargs["channel"] == "@user"
            and call.kwargs["source_message_id"] == 88
            and call.kwargs["stream_reply_id"] == 123
            and call.kwargs["counter_delta"] == 1
            for call in mock_log.call_args_list
        )
        assert any(
            call.args[0] == "stream_first_chunk_latency"
            and call.kwargs["channel"] == "@user"
            and call.kwargs["source_message_id"] == 88
            and call.kwargs["stream_reply_id"] == 123
            and call.kwargs["latency_seconds"] == "0.250000"
            for call in mock_log.call_args_list
        )

    def test_stream_response_logs_delayed_first_visible_update_when_latency_exceeds_target(
        self, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.edit_message = AsyncMock()
        stream = iter(
            [
                ModelStreamEvent("chunk", "late"),
                ModelStreamEvent("completion", "late"),
            ]
        )

        with (
            patch("tg_cli.listen.time.perf_counter", side_effect=[20.0, 22.4, 22.6]),
            patch("tg_cli.listen._emit_structured_log") as mock_log,
        ):
            response, _, stream_edit_error = asyncio.run(
                listen_module._stream_claude_response_with_edits(
                    stream=stream,
                    client=client,
                    chat="@user",
                    stream_reply_id=456,
                    source_message_id=99,
                    request_start_time_seconds=20.0,
                )
            )

        assert response == "late"
        assert stream_edit_error is None
        assert any(
            call.args[0] == "stream_first_visible_update_latency"
            and call.kwargs["latency_seconds"] == "2.600000"
            and call.kwargs["within_target"] is False
            for call in mock_log.call_args_list
        )
        assert any(
            call.args[0] == "stream_first_visible_update_delayed"
            and call.kwargs["latency_seconds"] == "2.600000"
            and call.kwargs["latency_target_seconds"] == "2.000000"
            and call.kwargs["recovery_path"] == "typing_indicator_continues_or_fallback"
            for call in mock_log.call_args_list
        )

    def test_edit_stream_reply_with_retries_emits_retry_and_failure_reliability(
        self, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.edit_message = AsyncMock(
            side_effect=[RuntimeError("FLOOD_WAIT_2"), RuntimeError("FLOOD_WAIT_2")]
        )

        with (
            patch("tg_cli.listen._is_rate_limit_error", return_value=True),
            patch("tg_cli.listen.asyncio.sleep", new_callable=AsyncMock),
            patch("tg_cli.listen._emit_structured_log") as mock_log,
        ):
            result = asyncio.run(
                _edit_stream_reply_with_retries(
                    client=client,
                    chat="@user",
                    stream_reply_id="123",
                    text="hello",
                    min_interval_seconds=0,
                    max_retries=2,
                    base_backoff_seconds=0,
                    source_message_id="88",
                )
            )

        assert result == "FLOOD_WAIT_2"
        assert any(
            call.args[0] == "stream_retry"
            and call.kwargs["failure_category"] == "rate-limit"
            for call in mock_log.call_args_list
        )
        assert any(
            call.args[0] == "stream_failure"
            and call.kwargs["failure_category"] == "rate-limit"
            for call in mock_log.call_args_list
        )

    def test_send_stream_edit_fallback_emits_reliability_event(
        self, tmp_config: Path
    ) -> None:
        client = MagicMock()
        client.send_message = AsyncMock()

        with patch("tg_cli.listen._emit_structured_log") as mock_log:
            asyncio.run(
                listen_module._send_stream_edit_fallback_message(
                    client=client,
                    chat="@user",
                    response="Hello",
                    reply_to_message_id=99,
                    stream_reply_message_id=123,
                    source_message_id=88,
                    stream_edit_error="FLOOD_WAIT_2",
                )
            )

        assert any(
            call.args[0] == "stream_fallback"
            and call.kwargs["failure_category"] == "rate-limit"
            and call.kwargs["counter_delta"] == 1
            for call in mock_log.call_args_list
        )

    def test_append_transcript_entry_logs_structured_append(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        event = MagicMock()
        event.message.chat_id = 42

        with patch("tg_cli.listen.click.echo") as mock_echo:
            _append_transcript_entry(123, event, "assistant", "done", 77)

        lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert any(
            line.startswith("transcript_append")
            and "channel=42" in line
            and "source_message_id=77" in line
            and "role=assistant" in line
            for line in lines
        )

    def test_claude_reply_retries_stream_edit_on_rate_limit(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 70
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock(
            side_effect=[RuntimeError("FLOOD_WAIT_2"), None, None],
        )

        with (
            patch("tg_cli.listen.asyncio.sleep", new_callable=AsyncMock),
            patch("tg_cli.listen._get_stream_edit_min_interval_seconds", return_value=0),
            patch("tg_cli.listen._get_stream_edit_retry_attempts", return_value=2),
            patch("tg_cli.listen._get_stream_edit_backoff_seconds", return_value=0),
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "Hello "),
                        ModelStreamEvent("chunk", "stream."),
                        ModelStreamEvent("completion", "Hello stream."),
                    ]
                ),
            ),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 1
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 70
        assert client.edit_message.await_count == 3
        assert [call.args[2] for call in client.edit_message.await_args_list] == [
            "Hello ",
            "Hello ",
            "Hello stream.",
        ]

    def test_claude_reply_sends_fallback_after_edit_retry_exhaustion(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 71
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock(
            side_effect=[
                RuntimeError("FLOOD_WAIT_1"),
                RuntimeError("FLOOD_WAIT_1"),
            ],
        )

        with (
            patch("tg_cli.listen.asyncio.sleep", new_callable=AsyncMock),
            patch("tg_cli.listen._get_stream_edit_min_interval_seconds", return_value=0),
            patch("tg_cli.listen._get_stream_edit_retry_attempts", return_value=2),
            patch("tg_cli.listen._get_stream_edit_backoff_seconds", return_value=0),
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "Hello "),
                        ModelStreamEvent("completion", "Hello"),
                    ]
                ),
            ),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 2
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 71
        fallback_call = client.send_message.await_args_list[1]
        assert fallback_call.args[1] == "Hello"
        assert fallback_call.kwargs["reply_to"] == 71
        assert any(
            "stream_edit_terminal_error" in str(line.args[0])
            and "terminal_error_class=RuntimeError" in str(line.args[0])
            and "failure_detail=FLOOD_WAIT_1" in str(line.args[0])
            for line in mock_echo.call_args_list
        )

    def test_claude_reply_sends_fallback_when_final_stream_edit_fails(
        self, tmp_config: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 73
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock(
            side_effect=[None, RuntimeError("final edit failed")],
        )

        with (
            patch("tg_cli.listen._get_stream_edit_min_interval_seconds", return_value=0),
            patch("tg_cli.listen._get_stream_edit_retry_attempts", return_value=1),
            patch("tg_cli.listen._get_stream_edit_backoff_seconds", return_value=0),
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "Hello "),
                        ModelStreamEvent("completion", "Hello final"),
                    ]
                ),
            ),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 2
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 73
        fallback_call = client.send_message.await_args_list[1]
        assert fallback_call.args[1] == "Hello final"
        assert fallback_call.kwargs["reply_to"] == 73
        assert any(
            "stream_edit_terminal_error" in str(line.args[0])
            and "attempt=finalize" in str(line.args[0])
            and "reason=final edit failed" in str(line.args[0])
            for line in mock_echo.call_args_list
        )

    def test_stream_edit_respects_min_interval_between_requests(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 72
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        mock_sleep = AsyncMock()
        with (
            patch("tg_cli.listen.asyncio.sleep", mock_sleep),
            patch("tg_cli.listen._get_stream_edit_min_interval_seconds", return_value=0.5),
            patch("tg_cli.listen._get_stream_edit_retry_attempts", return_value=1),
            patch("tg_cli.listen._get_stream_edit_backoff_seconds", return_value=0),
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "first "),
                        ModelStreamEvent("chunk", "second"),
                        ModelStreamEvent("completion", "first second"),
                    ]
                ),
            ),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_sleep.assert_awaited()
        assert mock_sleep.await_count >= 2
        mock_sleep.assert_any_await(0.5)

    def test_claude_reply_sends_error_message_on_failure(
        self, tmp_config: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 31
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._run_claude_command",
                side_effect=[RuntimeError("boom"), RuntimeError("still failing")],
            ),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 2
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 31
        assert client.edit_message.await_count == 0
        assert client.send_message.await_args_list[1].args == (
            "@user",
            "Claude error after retry (2 attempts): attempt 1 failed: boom; attempt 2 failed: still failing",
        )
        assert client.send_message.await_args_list[1].kwargs["reply_to"] == 31
        mock_echo.assert_any_call(
            "Claude error after retry (2 attempts): attempt 1 failed: boom; attempt 2 failed: still failing",
            err=True,
        )

    def test_claude_reply_is_skipped_for_non_text(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 20
        event.message.media = MagicMock()
        event.message.media.photo = MagicMock()
        event.message.text = "ignored"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._download_media",
                return_value="/tmp/test-image.jpg",
            ) as mock_download,
            patch("tg_cli.listen._run_claude_command", return_value="done") as mock_run,
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_download.assert_called_once()
        mock_run.assert_called_once_with(
            "User: ignored", ANY, False, "/tmp/test-image.jpg"
        )
        assert client.send_message.await_count == 1
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 20
        assert client.edit_message.await_count == 1
        assert client.edit_message.await_args_list[0].args == ("@user", ANY, "done")
        status_lines = [call.args[0] for call in mock_echo.call_args_list]
        assert any(
            "Message 20 processed in" in str(line) and "status: success." in str(line)
            for line in status_lines
        )

    def test_claude_reply_downloads_image_attachment_and_passes_path(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.update_id = 999
        event.message.out = False
        event.message.id = 20
        event.message.media = MagicMock()
        event.message.media.photo = MagicMock()
        event.message.media.document = None
        event.message.text = "an image prompt"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._download_media",
                return_value="/tmp/test-image.jpg",
            ) as mock_download,
            patch("tg_cli.listen._run_claude_command", return_value="done") as mock_run,
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_download.assert_called_once()
        mock_run.assert_called_once_with(
            "User: an image prompt",
            ANY,
            True,
            "/tmp/test-image.jpg",
        )
        status_lines = [call.args[0] for call in mock_echo.call_args_list]
        assert any(
            "downloaded_claude_attachment update_id=999 message_id=20 attachment_path=/tmp/test-image.jpg"
            in str(line)
            for line in status_lines
        )

    def test_claude_reply_streams_supported_image_attachment_with_single_placeholder(
        self,
        tmp_config: Path,
        tmp_path: Path,
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 201
        event.message.media = MagicMock()
        event.message.media.photo = MagicMock()
        event.message.media.document = None
        event.message.text = "describe this image"

        attachment_path = tmp_path / "incoming-image.jpg"
        attachment_path.write_bytes(b"image")

        client = MagicMock()
        placeholder = MagicMock()
        placeholder.id = 9201
        client.send_message = AsyncMock(return_value=placeholder)
        client.edit_message = AsyncMock()

        with (
            patch("tg_cli.listen._download_media", return_value=str(attachment_path)),
            patch(
                "tg_cli.listen._run_claude_command_stream",
                return_value=iter(
                    [
                        ModelStreamEvent("chunk", "First "),
                        ModelStreamEvent("chunk", "pass"),
                        ModelStreamEvent("completion", "First pass complete"),
                    ]
                ),
            ) as mock_stream,
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_stream.assert_called_once_with(
            "User: describe this image",
            ANY,
            True,
            str(attachment_path),
        )
        assert client.send_message.await_count == 1
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 201
        assert client.edit_message.await_count == 3
        edit_calls = client.edit_message.await_args_list
        assert [call.args[1] for call in edit_calls] == [9201, 9201, 9201]
        assert [call.args[2] for call in edit_calls] == [
            "First ",
            "First pass",
            "First pass complete",
        ]
        assert not attachment_path.exists()

    def test_claude_reply_cleans_up_downloaded_image_attachment_after_success(
        self,
        tmp_config: Path,
        tmp_path: Path,
    ) -> None:
        event = MagicMock()
        event.update_id = 1001
        event.message.out = False
        event.message.id = 31
        event.message.media = MagicMock()
        event.message.media.photo = MagicMock()
        event.message.media.document = None
        event.message.text = "an image prompt"
        attachment_path = tmp_path / "image.jpg"
        attachment_path.write_text("image", encoding="utf-8")

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._download_media",
                return_value=str(attachment_path),
            ) as mock_download,
            patch("tg_cli.listen._run_claude_command", return_value="done") as mock_run,
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_download.assert_called_once()
        mock_run.assert_called_once_with(
            "User: an image prompt",
            ANY,
            True,
            str(attachment_path),
        )
        assert not attachment_path.exists()
        status_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert any(
            (
                "cleanup_claude_attachment update_id=1001 "
                "message_id=31 "
                f"attachment_path={attachment_path} "
                "status=success"
            )
            in line
            for line in status_lines
        )

    def test_claude_reply_cleans_up_downloaded_image_attachment_after_failure(
        self,
        tmp_config: Path,
        tmp_path: Path,
    ) -> None:
        event = MagicMock()
        event.update_id = 1002
        event.message.out = False
        event.message.id = 32
        event.message.media = MagicMock()
        event.message.media.photo = MagicMock()
        event.message.media.document = None
        event.message.text = "an image prompt"
        attachment_path = tmp_path / "image-fails.jpg"
        attachment_path.write_text("image", encoding="utf-8")

        client = MagicMock()
        client.send_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._download_media",
                return_value=str(attachment_path),
            ) as mock_download,
            patch(
                "tg_cli.listen._run_claude_command",
                side_effect=[RuntimeError("boom"), RuntimeError("still failing")],
            ) as mock_run,
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_download.assert_called_once()
        assert mock_run.call_count == 2
        assert not attachment_path.exists()
        status_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert any(
            (
                "cleanup_claude_attachment update_id=1002 "
                "message_id=32 "
                f"attachment_path={attachment_path} "
                "status=success"
            )
            in line
            for line in status_lines
        )

    def test_claude_reply_image_only_message_omits_empty_prompt(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 21
        event.message.media = MagicMock()
        event.message.media.photo = MagicMock()
        event.message.media.document = None
        event.message.text = ""

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._download_media",
                return_value="/tmp/only-image.jpg",
            ) as mock_download,
            patch("tg_cli.listen._run_claude_command") as mock_run,
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            mock_run.return_value = "done"
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_download.assert_called_once()
        mock_run.assert_called_once_with(
            None,
            ANY,
            False,
            "/tmp/only-image.jpg",
        )
        status_lines = [call.args[0] for call in mock_echo.call_args_list]
        assert any(
            "Message 21 processed in" in str(line) and "status: success." in str(line)
            for line in status_lines
        )

    def test_claude_reply_appends_vision_model_guidance(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 99
        event.message.media = MagicMock()
        event.message.media.photo = MagicMock()
        event.message.media.document = None
        event.message.text = "an image prompt"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._download_media",
                return_value="/tmp/vision-fallback.jpg",
            ),
            patch(
                "tg_cli.listen._run_claude_command",
                return_value="I can’t see the image content here.",
            ),
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert client.send_message.await_count == 1
        assert client.send_message.await_args_list[0].args == (
            "@user",
            CLAUDE_STREAM_PLACEHOLDER,
        )
        assert client.send_message.await_args_list[0].kwargs["reply_to"] == 99
        assert client.edit_message.await_count == 2
        first_message = client.edit_message.await_args_list[0].args[2]
        sent_message = client.edit_message.await_args_list[1].args[2]
        assert "I can’t see the image content here." in sent_message
        assert "vision-capable" in sent_message
        assert "I can’t see the image content here." in first_message

    def test_claude_reply_rejects_non_image_attachment(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 21
        event.message.media = MagicMock()
        event.message.media.photo = None
        event.message.media.document = MagicMock()
        event.message.media.document.mime_type = "application/pdf"
        event.message.text = "not image"

        client = MagicMock()
        client.send_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value="done") as mock_run,
            patch("tg_cli.listen._append_transcript_entry") as append_transcript,
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_run.assert_not_called()
        append_transcript.assert_called_once()
        assert append_transcript.call_args.args[2] == "user"
        assert "Unsupported attachment content" in append_transcript.call_args.args[3]
        client.send_message.assert_awaited_once_with(
            "@user",
            "Unsupported attachment type. Claude supports only photos and image documents.",
            reply_to=21,
        )
        status_lines = [call.args[0] for call in mock_echo.call_args_list]
        assert any(
            "Message 21 processed in" in str(line) and "status: skipped." in str(line)
            for line in status_lines
        )

    def test_claude_reply_rejects_non_image_attachment_without_streaming(
        self, tmp_config: Path
    ) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.id = 211
        event.message.media = MagicMock()
        event.message.media.photo = None
        event.message.media.document = MagicMock()
        event.message.media.document.mime_type = "application/pdf"
        event.message.text = "review this document"

        client = MagicMock()
        client.send_message = AsyncMock()
        client.edit_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command_stream") as mock_stream,
            patch("tg_cli.listen.click.echo"),
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_stream.assert_not_called()
        client.send_message.assert_awaited_once_with(
            "@user",
            "Unsupported attachment type. Claude supports only photos and image documents.",
            reply_to=211,
        )
        client.edit_message.assert_not_awaited()

    def test_claude_reply_sends_error_if_send_fails(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 40
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock(side_effect=RuntimeError("send failed"))

        with (
            patch("tg_cli.listen._run_claude_command", return_value="done"),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_echo.assert_any_call("Failed to send Claude response: send failed", err=True)

    def test_claude_reply_logs_processing_success(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 50
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()

        with (
            patch("tg_cli.listen._run_claude_command", return_value="done"),
            patch("tg_cli.listen.time.perf_counter", side_effect=[1.0, 1.2, 1.5, 2.25]),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        assert any(
            "Message 50 processed in 1.250s with status: success."
            in str(call.args[0])
            for call in mock_echo.call_args_list
        )

    def test_claude_reply_logs_processing_failure(self, tmp_config: Path) -> None:
        event = MagicMock()
        event.message.out = False
        event.message.media = None
        event.message.id = 60
        event.message.text = "hello"

        client = MagicMock()
        client.send_message = AsyncMock()

        with (
            patch(
                "tg_cli.listen._run_claude_command",
                side_effect=RuntimeError("boom"),
            ),
            patch("tg_cli.listen.time.perf_counter", side_effect=[10.0, 10.25, 10.5, 10.75]),
            patch("tg_cli.listen.click.echo") as mock_echo,
        ):
            asyncio.run(_run_claude_and_reply(client, "@user", event))

        mock_echo.assert_any_call(
            "Claude error after retry (2 attempts): attempt 1 failed: boom; attempt 2 failed: boom",
            err=True,
        )
        assert any(
            "Message 60 processed in 0.750s with status: failure."
            in str(call.args[0])
            for call in mock_echo.call_args_list
        )


class TestListenCommand:
    """Tests for the tg-cli listen CLI command."""

    def test_listen_requires_chat(self, tmp_config: Path, clean_env: None) -> None:
        """--chat is required when no default_chat is configured."""
        runner = CliRunner()
        save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": ""})
        result = runner.invoke(main, ["listen"])
        assert result.exit_code != 0
        assert "Missing required config keys" in result.output
        assert "default_chat" in result.output

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_prints_startup_confirmation(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """A startup confirmation message is printed when listener starts."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@user"])
        assert result.exit_code == 0
        assert "Listener started for @user (status: active)." in result.output
        assert "Press Ctrl+C to stop." in result.output

    @patch("tg_cli.listen.get_client")
    def test_listen_auth_error(
        self, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Authentication error is reported clearly."""
        from tg_cli.client import AuthenticationError

        mock_get_client.side_effect = AuthenticationError("Not authenticated")

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@user"])
        assert result.exit_code != 0
        assert "Not authenticated" in result.output

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_resolves_numeric_chat(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Numeric chat IDs are resolved to int."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "123456"])
        assert result.exit_code == 0
        # Verify the chat arg was resolved to int
        call_args = mock_listen.call_args
        assert call_args[0][1] == 123456

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_passes_json_flag(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """--json flag is forwarded to _listen."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@user", "--json"])
        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][2] is True  # as_json=True

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_passes_timeout(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """--timeout value is forwarded to _listen."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@user", "--timeout", "30"])
        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][3] == 30  # timeout=30

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_passes_once_flag(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """--once flag is forwarded to _listen."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@user", "--once"])
        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][4] is True  # once=True

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_string_chat_stays_string(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """String chat usernames are kept as strings."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@mychannel"])
        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][1] == "@mychannel"

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_uses_default_chat_from_config(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """default_chat from config is used when --chat is omitted."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        # Write a config with default_chat
        save_config({"api_id": "api-id", "api_hash": "api-hash", "default_chat": "@fromconfig"})

        runner = CliRunner()
        result = runner.invoke(main, ["listen"])
        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][1] == "@fromconfig"

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_passes_download_dir(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """--download-dir is forwarded to _listen."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        runner = CliRunner()
        result = runner.invoke(
            main, ["listen", "--chat", "@user", "--download-dir", "/tmp/dl"]
        )
        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][5] == "/tmp/dl"  # download_dir

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_download_dir_default_none(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """download_dir defaults to None when --download-dir is not specified."""
        mock_listen_async = AsyncMock()
        mock_listen.side_effect = mock_listen_async

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@user"])
        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][5] is None  # download_dir

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_passes_allowed_sender_ids_from_cli(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """CLI allowed sender IDs are forwarded to the listener runtime."""
        mock_listen.side_effect = AsyncMock()
        runner = CliRunner()

        result = runner.invoke(
            main,
            [
                "listen",
                "--chat",
                "@user",
                "--allowed-sender-id",
                "111",
                "--allowed-sender-id",
                "222",
            ],
        )

        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][8] == {111, 222}
        assert "Sender allowlist enabled: 111, 222" in result.output

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_uses_allowed_sender_ids_from_config(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Config allowlist is used when CLI sender IDs are omitted."""
        mock_listen.side_effect = AsyncMock()
        save_config(
            {
                "api_id": "api-id",
                "api_hash": "api-hash",
                "default_chat": "@seed-chat",
                "allowed_sender_ids": "111, 222",
            }
        )

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@user"])

        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][8] == {111, 222}
        assert "Sender allowlist enabled: 111, 222" in result.output

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_cli_allowed_sender_ids_override_config(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """CLI allowlist values take precedence over config values."""
        mock_listen.side_effect = AsyncMock()
        save_config(
            {
                "api_id": "api-id",
                "api_hash": "api-hash",
                "default_chat": "@seed-chat",
                "allowed_sender_ids": "111, 222",
            }
        )

        runner = CliRunner()
        result = runner.invoke(
            main,
            [
                "listen",
                "--chat",
                "@user",
                "--allowed-sender-id",
                "333",
            ],
        )

        assert result.exit_code == 0
        call_args = mock_listen.call_args
        assert call_args[0][8] == {333}
        assert "Sender allowlist enabled: 333" in result.output

    @patch("tg_cli.listen.get_client")
    @patch("tg_cli.listen._listen")
    def test_listen_invalid_allowed_sender_ids_in_config_exits_with_error(
        self, mock_listen: MagicMock, mock_get_client: MagicMock, tmp_config: Path
    ) -> None:
        """Invalid config allowlist values fail fast with a clear error."""
        mock_listen.side_effect = AsyncMock()
        save_config(
            {
                "api_id": "api-id",
                "api_hash": "api-hash",
                "default_chat": "@seed-chat",
                "allowed_sender_ids": "abc",
            }
        )

        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--chat", "@user"])

        assert result.exit_code != 0
        assert (
            "allowed_sender_ids must be a comma-separated list of numeric sender IDs."
            in result.output
        )
        mock_listen.assert_not_called()


class TestAllowedSenderIds:
    """Tests for allowlist parsing helpers."""

    def test_parse_allowed_sender_ids_empty(self) -> None:
        assert _parse_allowed_sender_ids(None) == set()
        assert _parse_allowed_sender_ids("") == set()
        assert _parse_allowed_sender_ids("   ") == set()

    def test_parse_allowed_sender_ids_parses_comma_separated_values(self) -> None:
        assert _parse_allowed_sender_ids("111,222, 333") == {111, 222, 333}

    def test_parse_allowed_sender_ids_ignores_empty_tokens(self) -> None:
        assert _parse_allowed_sender_ids("111, , 222,,") == {111, 222}

    def test_parse_allowed_sender_ids_raises_on_invalid_token(self) -> None:
        with pytest.raises(click.ClickException):
            _parse_allowed_sender_ids("111,abc,222")


class TestSessionControlCommands:
    """Tests for session command parsing and interception behavior."""

    def test_parse_session_command_new(self) -> None:
        command, error = _parse_session_control_command("/new")
        assert command == {"action": "new", "name": None}
        assert error is None

    def test_parse_session_command_reset(self) -> None:
        command, error = _parse_session_control_command("/reset")
        assert command == {"action": "reset", "name": None}
        assert error is None

    def test_parse_session_command_list(self) -> None:
        command, error = _parse_session_control_command("/list-sessions")
        assert command == {"action": "list-sessions", "name": None}
        assert error is None

    def test_parse_session_command_switch(self) -> None:
        command, error = _parse_session_control_command("/session alpha")
        assert command == {"action": "session", "name": "alpha"}
        assert error is None

    def test_parse_session_command_rejects_invalid_name_characters(self) -> None:
        command, error = _parse_session_control_command("/session alpha.beta")
        assert command is None
        assert error is not None
        assert "Invalid /session name." in error
        assert "/session <name>" in error

    def test_parse_session_command_ignores_non_commands(self) -> None:
        command, error = _parse_session_control_command("hello world")
        assert command is None
        assert error is None

    def test_parse_session_command_rejects_malformed_session(self) -> None:
        command, error = _parse_session_control_command("/session")
        assert command is None
        assert error is not None
        assert "Malformed /session command." in error
        assert "/session <name>" in error

    def test_parse_session_command_rejects_unknown_session_command(self) -> None:
        command, error = _parse_session_control_command("/sessionx foo")
        assert command is None
        assert error == SESSION_COMMAND_UNKNOWN_MESSAGE

    def test_parse_session_command_rejects_extra_args(self) -> None:
        command, error = _parse_session_control_command("/new now")
        assert command is None
        assert error is not None
        assert "Malformed /new command." in error

    def test_handle_session_control_command_returns_false_for_non_command(self) -> None:
        event = MagicMock()
        event.message.text = "plain message"
        event.message.id = 12
        client = MagicMock()
        client.send_message = AsyncMock()

        handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

        assert handled is False
        client.send_message.assert_not_awaited()

    def test_handle_session_control_command_new_creates_and_activates_session(
        self,
    ) -> None:
        event = MagicMock()
        event.message.text = "/new"
        event.message.id = 13
        event.message.chat_id = 12345
        event.message.sender_id = 777
        event.message.post = False
        client = MagicMock()
        client.send_message = AsyncMock()

        scope_key = _get_channel_session_key("@chat", event)
        listen_module._append_channel_turn(scope_key, "user", "existing user turn", "1")
        listen_module._append_channel_turn(
            scope_key, "assistant", "existing assistant turn", "2"
        )
        listen_module._CLAUDE_SESSIONS[scope_key] = "thread-default"

        handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

        assert handled is True
        client.send_message.assert_awaited_once()
        message_text = client.send_message.await_args.args[1]
        assert "Created and activated new session:" in message_text
        assert client.send_message.await_args.kwargs["reply_to"] == 13
        active_runtime_key = listen_module._get_active_channel_session_key(scope_key)
        assert active_runtime_key != scope_key
        assert active_runtime_key.startswith(f"{scope_key}:session:session-")
        assert listen_module._CLAUDE_SESSIONS[scope_key] == "thread-default"
        preserved_history = _get_channel_session_history(scope_key)
        assert [turn["content"] for turn in preserved_history] == [
            "existing user turn",
            "existing assistant turn",
        ]

    def test_handle_session_control_command_new_uses_unique_session_ids(self) -> None:
        event = MagicMock()
        event.message.text = "/new"
        event.message.id = 15
        event.message.chat_id = 12345
        event.message.sender_id = 777
        event.message.post = False
        client = MagicMock()
        client.send_message = AsyncMock()

        scope_key = _get_channel_session_key("@chat", event)

        first_handled = asyncio.run(_handle_session_control_command(client, "@chat", event))
        assert first_handled is True
        first_runtime_key = listen_module._get_active_channel_session_key(scope_key)
        first_history = _get_channel_session_history(first_runtime_key)
        listen_module._append_channel_turn(first_runtime_key, "user", "first session", "16")
        assert first_history[0]["content"] == "first session"

        second_handled = asyncio.run(_handle_session_control_command(client, "@chat", event))
        assert second_handled is True
        second_runtime_key = listen_module._get_active_channel_session_key(scope_key)

        assert first_runtime_key != second_runtime_key
        assert _get_channel_session_history(first_runtime_key)[0]["content"] == "first session"
        assert _get_channel_session_history(second_runtime_key) == []

    def test_handle_session_control_command_session_creates_and_activates_when_missing(
        self,
    ) -> None:
        event = MagicMock()
        event.message.text = "/session alpha_1"
        event.message.id = 17
        event.message.chat_id = 12345
        event.message.sender_id = 777
        event.message.post = False
        client = MagicMock()
        client.send_message = AsyncMock()

        scope_key = _get_channel_session_key("@chat", event)

        handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

        assert handled is True
        client.send_message.assert_awaited_once()
        message_text = client.send_message.await_args.args[1]
        assert message_text == "Created and activated session: alpha_1"
        assert client.send_message.await_args.kwargs["reply_to"] == 17
        assert listen_module._get_active_channel_session_key(scope_key) == (
            f"{scope_key}:session:alpha_1"
        )

    def test_handle_session_control_command_session_switches_existing(self) -> None:
        event = MagicMock()
        event.message.text = "/session alpha"
        event.message.id = 18
        event.message.chat_id = 12345
        event.message.sender_id = 777
        event.message.post = False
        client = MagicMock()
        client.send_message = AsyncMock()

        scope_key = _get_channel_session_key("@chat", event)
        existing_runtime_key = listen_module._scope_session_runtime_key(scope_key, "alpha")
        listen_module._activate_scope_session(scope_key, "alpha")
        listen_module._append_channel_turn(existing_runtime_key, "user", "keep me", "42")
        listen_module._activate_scope_session(scope_key, "other")

        handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

        assert handled is True
        client.send_message.assert_awaited_once()
        message_text = client.send_message.await_args.args[1]
        assert message_text == "Switched to session: alpha"
        assert client.send_message.await_args.kwargs["reply_to"] == 18
        assert listen_module._get_active_channel_session_key(scope_key) == existing_runtime_key
        preserved_history = _get_channel_session_history(existing_runtime_key)
        assert [turn["content"] for turn in preserved_history] == ["keep me"]

    def test_handle_session_control_command_list_sessions_empty_scope(self) -> None:
        event = MagicMock()
        event.message.text = "/list-sessions"
        event.message.id = 130
        event.message.chat_id = 12345
        event.message.sender_id = 777
        event.message.post = False
        client = MagicMock()
        client.send_message = AsyncMock()

        handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

        assert handled is True
        client.send_message.assert_awaited_once()
        message_text = client.send_message.await_args.args[1]
        assert message_text == "No named sessions found in this scope.\nActive session: default"
        assert client.send_message.await_args.kwargs["reply_to"] == 130

    def test_handle_session_control_command_list_sessions_marks_active_session(self) -> None:
        event = MagicMock()
        event.message.text = "/list-sessions"
        event.message.id = 131
        event.message.chat_id = 12345
        event.message.sender_id = 777
        event.message.post = False
        client = MagicMock()
        client.send_message = AsyncMock()

        scope_key = _get_channel_session_key("@chat", event)
        listen_module._activate_scope_session(scope_key, "beta")
        listen_module._activate_scope_session(scope_key, "alpha")

        handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

        assert handled is True
        client.send_message.assert_awaited_once()
        message_text = client.send_message.await_args.args[1]
        assert message_text == (
            "Sessions in this scope:\n"
            "- default\n"
            "- alpha (active)\n"
            "- beta"
        )
        assert client.send_message.await_args.kwargs["reply_to"] == 131

    def test_handle_session_control_command_list_sessions_is_scope_isolated(self) -> None:
        event = MagicMock()
        event.message.text = "/list-sessions"
        event.message.id = 132
        event.message.chat_id = 12345
        event.message.sender_id = 777
        event.message.post = False
        client = MagicMock()
        client.send_message = AsyncMock()

        scope_key = _get_channel_session_key("@chat", event)
        listen_module._activate_scope_session(scope_key, "focus")

        other_event = MagicMock()
        other_event.message.chat_id = 12345
        other_event.message.sender_id = 999
        other_event.message.post = False
        other_scope_key = _get_channel_session_key("@chat", other_event)
        listen_module._activate_scope_session(other_scope_key, "other-sender")

        handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

        assert handled is True
        client.send_message.assert_awaited_once()
        message_text = client.send_message.await_args.args[1]
        assert "- focus (active)" in message_text
        assert "other-sender" not in message_text
        assert client.send_message.await_args.kwargs["reply_to"] == 132

    def test_handle_session_control_command_reset_wipes_scope_state(self, tmp_path: Path) -> None:
        event = MagicMock()
        event.message.text = "/reset"
        event.message.id = 133
        event.message.chat_id = 12345
        event.message.sender_id = 777
        event.message.post = False
        client = MagicMock()
        client.send_message = AsyncMock()

        other_event = MagicMock()
        other_event.message.chat_id = 12345
        other_event.message.sender_id = 999
        other_event.message.post = False

        scope_key = _get_channel_session_key("@chat", event)
        alpha_runtime_key = listen_module._scope_session_runtime_key(scope_key, "alpha")
        beta_runtime_key = listen_module._scope_session_runtime_key(scope_key, "beta")
        other_scope_key = _get_channel_session_key("@chat", other_event)
        other_runtime_key = listen_module._scope_session_runtime_key(other_scope_key, "keep")
        storage_dir = tmp_path / "sessions"

        with patch("tg_cli.listen._get_session_storage_dir", return_value=storage_dir):
            listen_module._activate_scope_session(scope_key, "alpha")
            listen_module._activate_scope_session(scope_key, "beta")
            listen_module._append_channel_turn(scope_key, "user", "default scope", "1")
            listen_module._append_channel_turn(alpha_runtime_key, "user", "alpha scope", "2")
            listen_module._append_channel_turn(beta_runtime_key, "user", "beta scope", "3")
            listen_module._CLAUDE_SESSIONS[scope_key] = "thread-default"
            listen_module._CLAUDE_SESSIONS[alpha_runtime_key] = "thread-alpha"
            listen_module._CLAUDE_SESSIONS[beta_runtime_key] = "thread-beta"
            listen_module._persist_claude_session_thread(scope_key, "thread-default")
            listen_module._persist_claude_session_thread(alpha_runtime_key, "thread-alpha")
            listen_module._persist_claude_session_thread(beta_runtime_key, "thread-beta")

            listen_module._activate_scope_session(other_scope_key, "keep")
            listen_module._append_channel_turn(other_runtime_key, "user", "other scope", "4")
            listen_module._CLAUDE_SESSIONS[other_runtime_key] = "thread-keep"
            listen_module._persist_claude_session_thread(other_runtime_key, "thread-keep")

            handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

            assert handled is True
            client.send_message.assert_awaited_once()
            message_text = client.send_message.await_args.args[1]
            assert message_text == SESSION_RESET_SUCCESS_MESSAGE
            assert client.send_message.await_args.kwargs["reply_to"] == 133
            assert listen_module._get_active_channel_session_key(scope_key) == scope_key
            assert "alpha" not in listen_module._scope_session_names(scope_key)
            assert "beta" not in listen_module._scope_session_names(scope_key)

            assert scope_key not in listen_module._CONVERSATION_SESSIONS
            assert alpha_runtime_key not in listen_module._CONVERSATION_SESSIONS
            assert beta_runtime_key not in listen_module._CONVERSATION_SESSIONS
            assert scope_key not in listen_module._CLAUDE_SESSIONS
            assert alpha_runtime_key not in listen_module._CLAUDE_SESSIONS
            assert beta_runtime_key not in listen_module._CLAUDE_SESSIONS

            assert not listen_module._scope_session_file_path(scope_key).exists()
            assert not listen_module._scope_session_file_path(alpha_runtime_key).exists()
            assert not listen_module._scope_session_file_path(beta_runtime_key).exists()

            assert listen_module._get_active_scope_session_name(other_scope_key) == "keep"
            assert other_runtime_key in listen_module._CONVERSATION_SESSIONS
            assert listen_module._CLAUDE_SESSIONS[other_runtime_key] == "thread-keep"
            assert listen_module._scope_session_file_path(other_runtime_key).exists()

    def test_handle_session_control_command_replies_for_invalid_command(self) -> None:
        event = MagicMock()
        event.message.text = "/session"
        event.message.id = 14
        client = MagicMock()
        client.send_message = AsyncMock()

        handled = asyncio.run(_handle_session_control_command(client, "@chat", event))

        assert handled is True
        client.send_message.assert_awaited_once()
        message_text = client.send_message.await_args.args[1]
        assert "Malformed /session command." in message_text
        assert "/list-sessions" in message_text
        assert client.send_message.await_args.kwargs["reply_to"] == 14


class TestListenChatModeHelpers:
    """Tests for chat-mode and allowlist sender resolution helpers."""

    def _make_event(
        self,
        *,
        chat_id: int | str | None,
        sender_id: int | None,
        out: bool = False,
        post: bool = False,
    ) -> MagicMock:
        event = MagicMock()
        event.message.chat_id = chat_id
        event.message.sender_id = sender_id
        event.message.out = out
        event.message.post = post
        return event

    def test_resolve_event_chat_target_prefers_event_chat_id(self) -> None:
        event = self._make_event(chat_id=-10012345, sender_id=999)
        assert _resolve_event_chat_target("@configured-chat", event) == -10012345

    def test_resolve_event_chat_target_falls_back_to_configured_chat(self) -> None:
        event = self._make_event(chat_id=None, sender_id=999)
        assert _resolve_event_chat_target("@configured-chat", event) == "@configured-chat"

    def test_resolve_sender_id_for_allowlist_prefers_sender_id(self) -> None:
        event = self._make_event(chat_id=-10012345, sender_id=777)
        assert _resolve_sender_id_for_allowlist(event) == 777

    def test_resolve_sender_id_for_allowlist_uses_channel_chat_id_for_posts(self) -> None:
        event = self._make_event(
            chat_id=-10012345,
            sender_id=None,
            post=True,
        )
        assert _resolve_sender_id_for_allowlist(event) == -10012345

    def test_resolve_sender_id_for_allowlist_returns_none_when_sender_unknown(self) -> None:
        event = self._make_event(chat_id=-10012345, sender_id=None, post=False)
        assert _resolve_sender_id_for_allowlist(event) is None

    def test_is_sender_allowed_accepts_matching_sender(self) -> None:
        event = self._make_event(chat_id=-10012345, sender_id=777)
        assert _is_sender_allowed(event, {777})

    def test_is_sender_allowed_rejects_non_matching_sender(self) -> None:
        event = self._make_event(chat_id=-10012345, sender_id=777)
        assert not _is_sender_allowed(event, {888})

    def test_is_sender_allowed_accepts_outgoing_messages(self) -> None:
        event = self._make_event(chat_id=-10012345, sender_id=777, out=True)
        assert _is_sender_allowed(event, {888})

    def test_is_sender_allowed_accepts_channel_post_when_channel_is_allowlisted(self) -> None:
        event = self._make_event(
            chat_id=-10012345,
            sender_id=None,
            post=True,
        )
        assert _is_sender_allowed(event, {-10012345})


class TestFormatMediaInfo:
    """Tests for _format_media_info attachment metadata output."""

    def test_no_media_returns_empty(self) -> None:
        msg = MagicMock()
        msg.media = None
        assert _format_media_info(msg) == ""

    def test_document_with_filename_and_size(self) -> None:
        msg = MagicMock()
        attr = MagicMock()
        attr.file_name = "report.pdf"
        msg.media.document.attributes = [attr]
        msg.media.document.size = 2048
        result = _format_media_info(msg)
        assert "[file: report.pdf (2.0KB)]" in result

    def test_document_large_file_mb(self) -> None:
        msg = MagicMock()
        attr = MagicMock()
        attr.file_name = "video.mp4"
        msg.media.document.attributes = [attr]
        msg.media.document.size = 5 * 1024 * 1024
        result = _format_media_info(msg)
        assert "[file: video.mp4 (5.0MB)]" in result

    def test_document_small_file_bytes(self) -> None:
        msg = MagicMock()
        attr = MagicMock()
        attr.file_name = "tiny.txt"
        msg.media.document.attributes = [attr]
        msg.media.document.size = 100
        result = _format_media_info(msg)
        assert "[file: tiny.txt (100B)]" in result

    def test_document_no_filename_shows_unknown(self) -> None:
        msg = MagicMock()
        attr = MagicMock()
        attr.file_name = None
        msg.media.document.attributes = [attr]
        msg.media.document.size = 1024
        result = _format_media_info(msg)
        assert "[file: unknown" in result

    def test_photo_media(self) -> None:
        msg = MagicMock()
        msg.media.document = None
        size_obj = MagicMock()
        size_obj.size = 50000
        msg.media.photo.sizes = [size_obj]
        result = _format_media_info(msg)
        assert "[file: photo.jpg" in result
        assert "48.8KB" in result

    def test_unknown_media_type(self) -> None:
        msg = MagicMock()
        msg.media.document = None
        msg.media.photo = None
        result = _format_media_info(msg)
        assert "[file: unknown]" == result


class TestFormatMessageMedia:
    """Tests for _format_message including media metadata."""

    def _make_event_with_media(
        self,
        text: str = "",
        filename: str = "doc.pdf",
        file_size: int = 2048,
    ) -> MagicMock:
        event = MagicMock()
        event.message.date = datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        event.message.text = text
        event.message.sender_id = 123
        sender = MagicMock()
        sender.first_name = "Alice"
        sender.last_name = None
        event.message.sender = sender
        # Set up media
        attr = MagicMock()
        attr.file_name = filename
        event.message.media.document.attributes = [attr]
        event.message.media.document.size = file_size
        return event

    def test_media_only_message_shows_file_info(self) -> None:
        event = self._make_event_with_media(text="")
        result = _format_message(event)
        assert "[file: doc.pdf" in result

    def test_text_plus_media_shows_both(self) -> None:
        event = self._make_event_with_media(text="see attached")
        result = _format_message(event)
        assert "see attached" in result
        assert "[file: doc.pdf" in result

    def test_no_media_shows_text_only(self) -> None:
        event = MagicMock()
        event.message.date = datetime(2025, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        event.message.text = "plain text"
        event.message.media = None
        event.message.sender_id = 123
        sender = MagicMock()
        sender.first_name = "Alice"
        sender.last_name = None
        event.message.sender = sender
        result = _format_message(event)
        assert "plain text" in result
        assert "[file:" not in result


class TestMessageToDictMedia:
    """Tests for _message_to_dict attachment metadata fields."""

    def test_document_attachment_in_dict(self) -> None:
        event = MagicMock()
        event.message.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        event.message.text = ""
        event.message.sender_id = 100
        event.message.id = 200
        event.message.sender = None
        attr = MagicMock()
        attr.file_name = "report.pdf"
        event.message.media.document.attributes = [attr]
        event.message.media.document.size = 4096

        result = _message_to_dict(event)
        assert result["has_media"] is True
        assert result["attachment"] == {"filename": "report.pdf", "size": 4096}

    def test_photo_attachment_in_dict(self) -> None:
        event = MagicMock()
        event.message.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        event.message.text = ""
        event.message.sender_id = 100
        event.message.id = 200
        event.message.sender = None
        event.message.media.document = None
        size_obj = MagicMock()
        size_obj.size = 50000
        event.message.media.photo.sizes = [size_obj]

        result = _message_to_dict(event)
        assert result["has_media"] is True
        assert result["attachment"] == {"filename": "photo.jpg", "size": 50000}

    def test_no_media_no_attachment_key(self) -> None:
        event = MagicMock()
        event.message.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
        event.message.text = "hello"
        event.message.media = None
        event.message.sender_id = 100
        event.message.id = 200
        event.message.sender = None

        result = _message_to_dict(event)
        assert result["has_media"] is False
        assert "attachment" not in result
