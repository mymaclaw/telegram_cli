"""Tests for tg_cli.agents module commands."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from typing import cast
from unittest.mock import patch

from click.testing import CliRunner

from tg_cli.cli import main

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


def _read_config(config_path: Path) -> dict[str, str]:
    with open(config_path, "rb") as handle:
        return cast(dict[str, str], tomllib.load(handle))


class TestAgentsConfigure:
    def test_configure_agent_non_interactive_writes_profile(self, tmp_path: Path) -> None:
        runner = CliRunner()
        base = tmp_path / "agents"

        result = runner.invoke(
            main,
            [
                "agents",
                "configure",
                "--name",
                "planner",
                "--home-base",
                str(base),
                "--api-id",
                "12345",
                "--api-hash",
                "abc123",
                "--bot-token",
                "111:token",
                "--default-chat",
                "@planner_channel",
                "--owner-id",
                "123456789",
                "--no-interactive",
            ],
        )

        assert result.exit_code == 0
        config_path = base / "planner" / ".tg-cli" / "config.toml"
        assert config_path.exists()
        config = _read_config(config_path)
        assert config["api_id"] == "12345"
        assert config["api_hash"] == "abc123"
        assert config["bot_token"] == "111:token"
        assert config["default_chat"] == "@planner_channel"
        assert config["allowed_sender_ids"] == "123456789"

    def test_configure_agent_interactive_prompts_missing_values(self, tmp_path: Path) -> None:
        runner = CliRunner()
        base = tmp_path / "agents"
        result = runner.invoke(
            main,
            ["agents", "configure", "--name", "coder", "--home-base", str(base)],
            input="22222\nhash-222\n222:token\n@coder_channel\n987654321\n",
        )

        assert result.exit_code == 0
        config = _read_config(base / "coder" / ".tg-cli" / "config.toml")
        assert config["api_id"] == "22222"
        assert config["api_hash"] == "hash-222"
        assert config["default_chat"] == "@coder_channel"
        assert config["bot_token"] == "222:token"
        assert config["allowed_sender_ids"] == "987654321"


class TestAgentsListenTmux:
    def test_listen_tmux_starts_session(self, tmp_path: Path) -> None:
        runner = CliRunner()
        base = tmp_path / "agents"
        config_path = base / "planner" / ".tg-cli" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            "\n".join(
                [
                    'api_id = "12345"',
                    'api_hash = "abc123"',
                    'default_chat = "@planner_channel"',
                ]
            ),
            encoding="utf-8",
        )

        calls: list[list[str]] = []

        def fake_run(
            args: list[str],
            check: bool = False,
            capture_output: bool = False,
            text: bool = False,
            env: dict[str, str] | None = None,
        ) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            if args[:2] == ["tmux", "-V"]:
                return subprocess.CompletedProcess(args, 0, "tmux 3.2", "")
            if args[:2] == ["tmux", "has-session"]:
                return subprocess.CompletedProcess(args, 1, "", "")
            if args[:2] == ["tmux", "new-session"]:
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[:2] == ["tmux", "kill-session"]:
                return subprocess.CompletedProcess(args, 0, "", "")
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch("tg_cli.agents.subprocess.run", side_effect=fake_run):
            result = runner.invoke(
                main,
                [
                    "agents",
                    "listen-tmux",
                    "--name",
                    "planner",
                    "--home-base",
                    str(base),
                    "--allowed-sender-id",
                    "123456789",
                    "--cli-bin",
                    "tg-cli-v3",
                ],
            )

        assert result.exit_code == 0
        new_session_calls = [call for call in calls if call[:2] == ["tmux", "new-session"]]
        assert len(new_session_calls) == 1
        command_str = new_session_calls[0][-1]
        assert "tg-cli-v3 listen --chat @planner_channel --allowed-sender-id 123456789" in command_str
