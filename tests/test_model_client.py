"""Tests for model client abstractions."""
import pytest

from tg_cli.model_client import (
    ModelStreamError,
    ModelStreamEvent,
    NonStreamingModelAdapter,
)


def _sync_provider_response(
    message_text: str | None = None,
    chat: str | int | None = None,
    dangerous: bool = False,
    attachment_path: str | None = None,
) -> str:
    assert message_text == "hello"
    assert chat == "chat"
    assert dangerous is False
    assert attachment_path is None
    return "ok"


def test_non_streaming_adapter_emits_chunk_and_completion() -> None:
    client = NonStreamingModelAdapter("claude", _sync_provider_response)
    events = list(client.stream("hello", "chat", False, None))
    assert len(events) == 2
    assert events[0] == ModelStreamEvent("chunk", "ok")
    assert events[1] == ModelStreamEvent("completion", "ok")


def test_non_streaming_adapter_wraps_provider_errors() -> None:
    def _failing_provider(
        message_text: str | None = None,
        chat: str | int | None = None,
        dangerous: bool = False,
        attachment_path: str | None = None,
    ) -> str:
        raise RuntimeError("boom")

    client = NonStreamingModelAdapter("claude", _failing_provider)

    with pytest.raises(ModelStreamError) as exc_info:
        list(client.stream("hello", "chat"))

    assert exc_info.value.provider == "claude"
    assert exc_info.value.message == "boom"
