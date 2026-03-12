"""Regression coverage for streaming behavior in the listener.

These tests validate the chunk delivery path end-to-end and ensure edit retries
behave predictably under rate limits.
"""

import asyncio
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tg_cli.listen import (
    CLAUDE_STREAM_PLACEHOLDER,
    _emit_typing_indicator_until_stopped,
    _edit_stream_reply_with_retries,
    _run_claude_and_reply,
)
from tg_cli.model_client import ModelStreamEvent


def _make_event(message_id: int, text: str = "hello", chat_id: int = 123) -> Any:
    event = MagicMock()
    event.update_id = message_id
    event.message.out = False
    event.message.id = message_id
    event.message.media = None
    event.message.text = text
    event.message.chat_id = chat_id
    event.message.sender_id = 456
    event.message.date = datetime(2025, 6, 1, 10, 30, 0, tzinfo=timezone.utc)
    event.message.sender = None
    return event


def test_chunked_response_uses_single_stream_message_for_edits(tmp_config: Any) -> None:
    event = _make_event(75, "hello")

    client = MagicMock()
    stream_reply_message = MagicMock()
    stream_reply_message.id = "stream-msg-75"
    client.send_message = AsyncMock(return_value=stream_reply_message)
    client.edit_message = AsyncMock()

    with (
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
    send_call = client.send_message.await_args_list[0]
    assert send_call.args == ("@user", CLAUDE_STREAM_PLACEHOLDER)
    assert send_call.kwargs["reply_to"] == 75
    assert client.edit_message.await_count == 2
    edit_calls = client.edit_message.await_args_list
    assert edit_calls[0].args == ("@user", "stream-msg-75", "Hello ")
    assert edit_calls[1].args == ("@user", "stream-msg-75", "Hello stream.")


def test_completion_only_stream_finalizes_existing_placeholder(tmp_config: Any) -> None:
    event = _make_event(76, "hello")

    client = MagicMock()
    stream_reply_message = MagicMock()
    stream_reply_message.id = "stream-msg-76"
    client.send_message = AsyncMock(return_value=stream_reply_message)
    client.edit_message = AsyncMock()

    with (
        patch(
            "tg_cli.listen._run_claude_command_stream",
            return_value=iter(
                [
                    ModelStreamEvent("completion", "Final completion text."),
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
    assert client.edit_message.await_count == 1
    assert client.edit_message.await_args_list[0].args == (
        "@user",
        "stream-msg-76",
        "Final completion text.",
    )


def test_edit_retries_apply_backoff_between_attempts(tmp_config: Any) -> None:
    client = MagicMock()
    client.edit_message = AsyncMock(
        side_effect=[RuntimeError("rate limited"), RuntimeError("rate limited"), None]
    )

    mocked_sleep = AsyncMock()
    with (
        patch("tg_cli.listen.asyncio.sleep", mocked_sleep),
        patch("tg_cli.listen._is_rate_limit_error", return_value=True),
        patch("tg_cli.listen._extract_flood_wait_seconds", return_value=None),
        patch(
            "tg_cli.listen._stream_edit_retry_wait_seconds",
            side_effect=[0.5, 1.0],
        ),
        patch("tg_cli.listen._emit_structured_log"),
    ):
        result = asyncio.run(
            _edit_stream_reply_with_retries(
                client=client,
                chat="@user",
                stream_reply_id="stream-msg-1",
                text="hello",
                min_interval_seconds=0,
                max_retries=3,
                base_backoff_seconds=0.5,
                source_message_id=42,
            )
        )

    assert result is None
    assert mocked_sleep.await_count >= 2
    first_retry_wait = mocked_sleep.await_args_list[0].args[0]
    second_retry_wait = mocked_sleep.await_args_list[1].args[0]
    assert first_retry_wait == 0.5
    assert second_retry_wait == 1.0


@pytest.mark.parametrize(
    ("chat_target", "event_chat_id"),
    [
        ("@direct-user", 123),
        (-1004567890123, -1004567890123),
    ],
)
def test_stream_edit_retry_exhaustion_sends_fallback_message(
    tmp_config: Any,
    chat_target: str | int,
    event_chat_id: int,
) -> None:
    event = _make_event(71, "hello", chat_id=event_chat_id)

    client = MagicMock()
    stream_reply_message = MagicMock()
    stream_reply_message.id = "stream-msg-71"
    client.send_message = AsyncMock(
        side_effect=[stream_reply_message, MagicMock(id="fallback-msg")]
    )
    client.edit_message = AsyncMock(
        side_effect=[
            RuntimeError("FLOOD_WAIT_1"),
            RuntimeError("FLOOD_WAIT_1"),
        ]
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
        patch("tg_cli.listen.click.echo"),
    ):
        asyncio.run(_run_claude_and_reply(client, chat_target, event))

    assert client.send_message.await_count == 2
    placeholder_call = client.send_message.await_args_list[0]
    fallback_call = client.send_message.await_args_list[1]
    assert placeholder_call.args == (chat_target, CLAUDE_STREAM_PLACEHOLDER)
    assert placeholder_call.kwargs["reply_to"] == 71
    assert fallback_call.args[1] == "Hello"
    assert fallback_call.kwargs["reply_to"] == 71


def test_non_rate_limit_stream_edit_failure_sends_full_response_fallback(
    tmp_config: Any,
) -> None:
    event = _make_event(72, "hello")

    client = MagicMock()
    stream_reply_message = MagicMock()
    stream_reply_message.id = "stream-msg-72"
    client.send_message = AsyncMock(
        side_effect=[stream_reply_message, MagicMock(id="fallback-msg")]
    )
    client.edit_message = AsyncMock(side_effect=[RuntimeError("edit exploded")])

    with (
        patch("tg_cli.listen._get_stream_edit_min_interval_seconds", return_value=0),
        patch("tg_cli.listen._get_stream_edit_retry_attempts", return_value=2),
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
        patch("tg_cli.listen.click.echo"),
    ):
        asyncio.run(_run_claude_and_reply(client, "@user", event))

    assert client.send_message.await_count == 2
    placeholder_call = client.send_message.await_args_list[0]
    fallback_call = client.send_message.await_args_list[1]
    assert placeholder_call.args == ("@user", CLAUDE_STREAM_PLACEHOLDER)
    assert placeholder_call.kwargs["reply_to"] == 72
    assert fallback_call.args[1] == "Hello final"
    assert fallback_call.kwargs["reply_to"] == 72


class _TypingActionContext:
    def __init__(self, entered: list[tuple[str | int, str]], chat: str | int, action: str) -> None:
        self._entered = entered
        self._chat = chat
        self._action = action

    async def __aenter__(self) -> "_TypingActionContext":
        self._entered.append((self._chat, self._action))
        return self

    async def __aexit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        return False


@pytest.mark.parametrize(
    ("chat_target", "event_chat_id"),
    [
        ("@direct-user", 123),
        (-1004567890123, -1004567890123),
    ],
)
def test_typing_indicator_emits_during_claude_generation(
    tmp_config: Any,
    chat_target: str | int,
    event_chat_id: int,
) -> None:
    event = _make_event(80, "hello", chat_id=event_chat_id)

    client = MagicMock()
    stream_reply_message = MagicMock()
    stream_reply_message.id = "stream-msg-80"
    client.send_message = AsyncMock(return_value=stream_reply_message)
    client.edit_message = AsyncMock()
    typing_enters: list[tuple[str | int, str]] = []
    client.action = MagicMock(
        side_effect=lambda chat, action: _TypingActionContext(typing_enters, chat, action)
    )

    with (
        patch(
            "tg_cli.listen._run_claude_command_stream",
            return_value=iter(
                [
                    ModelStreamEvent("chunk", "Hello "),
                    ModelStreamEvent("completion", "Hello"),
                ]
            ),
        ),
        patch("tg_cli.listen._get_typing_indicator_interval_seconds", return_value=0.01),
        patch("tg_cli.listen.click.echo"),
    ):
        asyncio.run(_run_claude_and_reply(client, chat_target, event))

    assert typing_enters
    assert all(chat == chat_target and action == "typing" for chat, action in typing_enters)


def test_emit_typing_indicator_stops_when_stop_event_set() -> None:
    client = MagicMock()
    typing_enters: list[tuple[str | int, str]] = []
    client.action = MagicMock(
        side_effect=lambda chat, action: _TypingActionContext(typing_enters, chat, action)
    )
    stop_event = asyncio.Event()

    async def run_case() -> None:
        task = asyncio.create_task(
            _emit_typing_indicator_until_stopped(
                client=client,
                chat="@user",
                stop_event=stop_event,
                interval_seconds=0.01,
            )
        )
        await asyncio.sleep(0.03)
        stop_event.set()
        await task

    asyncio.run(run_case())

    assert typing_enters
    assert client.action.call_count >= 1
