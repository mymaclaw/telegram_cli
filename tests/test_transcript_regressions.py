"""Regression coverage for transcript persistence safety and formatting."""

from pathlib import Path

import pytest
from unittest.mock import MagicMock

from tg_cli.listen import (
    _append_transcript_entry,
    _split_transcript_entries,
)


def _chat_event(chat_id: int) -> MagicMock:
    event = MagicMock()
    message = MagicMock()
    message.chat_id = chat_id
    event.message = message
    return event


def test_append_transcript_entry_uses_stable_keyed_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    event = _chat_event(987)

    _append_transcript_entry(123, event, "user", "Hello transcript", 11)

    transcript_path = tmp_path / "transcripts" / "channel-987.md"
    assert transcript_path.exists()
    contents = transcript_path.read_text(encoding="utf-8")
    assert "timestamp_utc:" in contents
    assert "role: user" in contents
    assert "channel_id: 987" in contents
    assert "message_id: 11" in contents
    assert "Hello transcript" in contents
    entries = _split_transcript_entries(contents)
    assert len(entries) == 1
    assert entries[0].startswith("timestamp_utc:")


def test_append_transcript_entry_redacts_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    event = _chat_event(654)

    _append_transcript_entry(
        1,
        event,
        "user",
        "ak=AKIAABCDEFGHIJKLMNOP and sk-12345678901234567890",
        22,
    )

    contents = (tmp_path / "transcripts" / "channel-654.md").read_text(encoding="utf-8")
    assert "AKIAABCDEFGHIJKLMNOP" not in contents
    assert "12345678901234567890" not in contents
    assert "REDACTED\\_SECRET" in contents


def test_append_transcript_entry_escapes_markdown_control_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    event = _chat_event(321)

    _append_transcript_entry(
        1,
        event,
        "assistant",
        "control *bold* and _italic_ and `code` with [link](x) > quote",
        33,
    )

    contents = (tmp_path / "transcripts" / "channel-321.md").read_text(encoding="utf-8")
    assert "\\*bold\\*" in contents
    assert "\\_italic\\_" in contents
    assert "\\`code\\`" in contents
    assert "\\[link\\]\\(x\\)" in contents
    assert "\\> quote" in contents
