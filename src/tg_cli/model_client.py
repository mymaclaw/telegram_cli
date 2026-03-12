"""Model streaming abstractions used by the Telegram listener pipeline."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal, Protocol


ModelStreamEventType = Literal["chunk", "completion"]


@dataclass(frozen=True)
class ModelStreamEvent:
    """A streamed model output event."""

    event_type: ModelStreamEventType
    text: str


class ModelStreamError(RuntimeError):
    """Structured exception for model streaming failures."""

    def __init__(
        self,
        provider: str,
        message: str,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.message = message
        self.cause = cause


class StreamingModelClient:
    """Base class for providers that support streaming output."""

    def __init__(self, provider: str) -> None:
        self.provider = provider

    def stream(
        self,
        message_text: str | None = None,
        chat: str | int | None = None,
        dangerous: bool = False,
        attachment_path: str | None = None,
    ) -> Iterator[ModelStreamEvent]:
        """Yield incremental response chunks and completion events."""
        raise NotImplementedError


class _ModelExecutor(Protocol):
    def __call__(
        self,
        message_text: str | None = None,
        chat: str | int | None = None,
        dangerous: bool = False,
        attachment_path: str | None = None,
    ) -> str: ...


class NonStreamingModelAdapter(StreamingModelClient):
    """Adapt a blocking request/response interface to streaming events."""

    def __init__(
        self,
        provider: str,
        execute: _ModelExecutor,
    ) -> None:
        super().__init__(provider)
        self._execute = execute

    def stream(
        self,
        message_text: str | None = None,
        chat: str | int | None = None,
        dangerous: bool = False,
        attachment_path: str | None = None,
    ) -> Iterator[ModelStreamEvent]:
        try:
            if attachment_path is None:
                response = self._execute(
                    message_text,
                    chat,
                    dangerous,
                )
            else:
                response = self._execute(
                    message_text,
                    chat,
                    dangerous,
                    attachment_path,
                )
        except Exception as exc:
            raise ModelStreamError(self.provider, str(exc), exc) from exc

        if not response:
            raise ModelStreamError(self.provider, "Model returned empty response.")

        yield ModelStreamEvent("chunk", response)
        yield ModelStreamEvent("completion", response)
