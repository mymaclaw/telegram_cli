"""Tests for tg_cli.config module."""

import os
from pathlib import Path

import pytest
import tomli_w
from unittest.mock import patch

from tg_cli.config import (
    CONFIG_KEYS,
    REQUIRED_CONFIG_SCHEMA,
    ENV_MAP,
    SETUP_HINTS,
    DEFAULT_CONFIG,
    ensure_missing_required_config,
    get_missing_required_config_keys,
    get_config_value,
    resolve_config_value,
    load_config,
    save_config,
    render_config_setup_hint,
)


class TestLoadConfig:
    def test_returns_default_values_when_no_file(self, tmp_config: Path) -> None:
        result = load_config()
        assert result == DEFAULT_CONFIG

    def test_persists_default_values_when_file_missing(self, tmp_config: Path) -> None:
        config_file = tmp_config / "config.toml"
        assert not config_file.exists()
        result = load_config()
        assert result == DEFAULT_CONFIG
        with open(config_file, "rb") as f:
            persisted = load_config()
        assert persisted == DEFAULT_CONFIG

    def test_reads_existing_config(self, tmp_config: Path) -> None:
        config_file = tmp_config / "config.toml"
        with open(config_file, "wb") as f:
            tomli_w.dump({"api_id": "12345", "default_chat": "@user"}, f)

        result = load_config()
        assert result["api_id"] == "12345"
        assert result["default_chat"] == "@user"
        assert result["message_format"] == "text"
        assert result["download_dir"] == "."
        assert result["api_hash"] == ""


class TestSaveConfig:
    def test_creates_file(self, tmp_config: Path) -> None:
        save_config({"api_id": "99999"})
        result = load_config()
        assert result["api_id"] == "99999"

    def test_saves_with_secure_permissions_on_unix(self, tmp_config: Path) -> None:
        if os.name == "nt":
            return

        save_config({"api_id": "77777"})

        config_file = tmp_config / "config.toml"
        mode = os.stat(config_file).st_mode & 0o777
        assert mode == 0o600

    def test_overwrites_existing(self, tmp_config: Path) -> None:
        save_config({"api_id": "111"})
        save_config({"api_id": "222"})
        result = load_config()
        assert result["api_id"] == "222"


class TestGetConfigValue:
    def test_returns_none_when_not_set(self, tmp_config: Path, clean_env: None) -> None:
        assert get_config_value("api_id") is None

    def test_returns_file_value(self, tmp_config: Path, clean_env: None) -> None:
        save_config({"api_id": "12345"})
        assert get_config_value("api_id") == "12345"

    def test_env_overrides_file(self, tmp_config: Path) -> None:
        save_config({"api_id": "12345"})
        os.environ["TG_CLI_API_ID"] = "99999"
        try:
            assert get_config_value("api_id") == "99999"
        finally:
            del os.environ["TG_CLI_API_ID"]

    def test_all_config_keys_have_env_map(self) -> None:
        for key in CONFIG_KEYS:
            assert key in ENV_MAP, f"Config key '{key}' missing from ENV_MAP"


class TestResolveConfigValue:
    def test_resolve_config_value_precedence_between_sources(
        self,
        tmp_config: Path,
        clean_env: None,
    ) -> None:
        save_config({"api_id": "file-api-id"})
        os.environ["TG_CLI_API_ID"] = "env-api-id"
        try:
            assert resolve_config_value("api_id", cli_value="cli-api-id") == "cli-api-id"
            assert resolve_config_value("api_id", cli_value=" ") == "env-api-id"
        finally:
            del os.environ["TG_CLI_API_ID"]

        assert resolve_config_value("api_id", cli_value=" ") == "file-api-id"

    def test_resolve_config_value_falls_back_to_default(
        self,
        tmp_config: Path,
        clean_env: None,
    ) -> None:
        save_config({"claude_timeout_seconds": ""})
        assert resolve_config_value("claude_timeout_seconds") == "1200"

    def test_resolve_config_value_reads_bot_token_from_env(
        self,
        tmp_config: Path,
        clean_env: None,
    ) -> None:
        os.environ["TG_CLI_BOT_TOKEN"] = "123:bot-token"
        try:
            assert resolve_config_value("bot_token") == "123:bot-token"
        finally:
            del os.environ["TG_CLI_BOT_TOKEN"]

    def test_resolve_config_value_reads_typing_indicator_enabled_from_env(
        self,
        tmp_config: Path,
        clean_env: None,
    ) -> None:
        os.environ["TG_CLI_TYPING_INDICATOR_ENABLED"] = "false"
        try:
            assert resolve_config_value("typing_indicator_enabled") == "false"
        finally:
            del os.environ["TG_CLI_TYPING_INDICATOR_ENABLED"]

    def test_resolve_config_value_reads_typing_interval_from_env(
        self,
        tmp_config: Path,
        clean_env: None,
    ) -> None:
        os.environ["TG_CLI_TYPING_INDICATOR_INTERVAL_SECONDS"] = "2.5"
        try:
            assert resolve_config_value("typing_indicator_interval_seconds") == "2.5"
        finally:
            del os.environ["TG_CLI_TYPING_INDICATOR_INTERVAL_SECONDS"]


class TestRequiredConfigSchema:
    def test_required_schema_keys_are_in_deterministic_order(self) -> None:
        assert list(REQUIRED_CONFIG_SCHEMA) == [
            "api_id",
            "api_hash",
            "default_chat",
            "claude_timeout_seconds",
        ]


class TestMissingRequiredConfigKeys:
    def test_missing_required_keys_treats_blank_values_as_missing(
        self,
        tmp_config: Path,
        clean_env: None,
    ) -> None:
        save_config(
            {
                "api_id": "  ",
                "api_hash": "",
                "default_chat": "@chat",
            }
        )
        assert get_missing_required_config_keys() == ["api_id", "api_hash"]

    def test_missing_required_keys_follows_schema_order(self, tmp_config: Path, clean_env: None) -> None:
        save_config({"api_id": "111", "api_hash": "", "default_chat": "", "claude_timeout_seconds": "1200"})
        assert get_missing_required_config_keys() == ["api_hash", "default_chat"]


class TestEnsureMissingRequiredConfig:
    def test_ensure_missing_required_config_prompts_interactively_for_missing_values(
        self, tmp_config: Path
    ) -> None:
        with (
            patch("tg_cli.config.sys.stdin.isatty", return_value=True),
            patch("tg_cli.config.click.prompt", side_effect=["?", "api-id", "api-hash", "@chat"]),
            patch("tg_cli.config.render_config_setup_hint") as render_hint,
            patch("tg_cli.config.click.echo") as mock_echo,
        ):
            ensure_missing_required_config()

        log_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert any(line.startswith("setup_prompt_start") for line in log_lines)
        assert any("setup_prompt_key_start key=api_id" in line for line in log_lines)
        assert any("setup_prompt_key_end key=api_id" in line for line in log_lines)
        assert any("setup_prompt_key_hint key=api_id" in line for line in log_lines)
        assert any("setup_prompt_key_end key=default_chat" in line for line in log_lines)
        assert any(line.startswith("setup_prompt_end") and "status=complete" in line for line in log_lines)

        data = load_config()
        assert data["api_id"] == "api-id"
        assert data["api_hash"] == "api-hash"
        assert data["default_chat"] == "@chat"
        render_hint.assert_called_once_with("api_id")

    def test_ensure_missing_required_config_exits_non_interactively(self, tmp_config: Path) -> None:
        with patch("tg_cli.config.sys.stdin.isatty", return_value=False):
            with pytest.raises(SystemExit):
                ensure_missing_required_config()

    def test_ensure_missing_required_config_non_interactive_path_emits_clear_error(
        self,
        tmp_config: Path,
    ) -> None:
        save_config({"api_id": "", "api_hash": "   ", "default_chat": ""})
        with (
            patch("tg_cli.config.sys.stdin.isatty", return_value=False),
            patch("tg_cli.config.click.echo") as mock_echo,
        ):
            with pytest.raises(SystemExit):
                ensure_missing_required_config()

        echo_lines = [str(call.args[0]) for call in mock_echo.call_args_list]
        assert "Missing required config keys: api_id, api_hash, default_chat" in echo_lines
        assert any(line == "setup_prompt_end status=blocked reason=non-interactive" for line in echo_lines)

    def test_ensure_missing_required_config_reuses_values_on_subsequent_run(self, tmp_config: Path) -> None:
        with (
            patch("tg_cli.config.sys.stdin.isatty", return_value=True),
            patch("tg_cli.config.click.prompt", side_effect=["api-id", "api-hash", "@chat"]),
        ):
            ensure_missing_required_config()

        with (
            patch("tg_cli.config.sys.stdin.isatty", return_value=True),
            patch("tg_cli.config.click.prompt") as prompt,
        ):
            ensure_missing_required_config()

        prompt.assert_not_called()

    def test_ensure_missing_required_config_persists_with_secure_permissions_when_prompting(
        self,
        tmp_config: Path,
    ) -> None:
        if os.name == "nt":
            return

        with (
            patch("tg_cli.config.sys.stdin.isatty", return_value=True),
            patch("tg_cli.config.click.prompt", side_effect=["api-id", "api-hash", "@chat"]),
        ):
            ensure_missing_required_config()

        config_file = tmp_config / "config.toml"
        mode = os.stat(config_file).st_mode & 0o777
        assert mode == 0o600

    def test_ensure_missing_required_config_skips_when_keys_are_saved(self, tmp_config: Path) -> None:
        save_config(
            {
                "api_id": "api-id",
                "api_hash": "api-hash",
                "default_chat": "@chat",
            }
        )
        with (
            patch("tg_cli.config.sys.stdin.isatty", return_value=True),
            patch("tg_cli.config.click.prompt") as prompt,
        ):
            ensure_missing_required_config()

        prompt.assert_not_called()



class TestSetupHints:
    def test_setup_hints_cover_required_keys(self) -> None:
        for key in ["api_id", "api_hash", "default_chat", "claude_timeout_seconds"]:
            assert key in SETUP_HINTS

    def test_each_setup_hint_has_ordered_steps_and_example(self) -> None:
        for key, hint in SETUP_HINTS.items():
            steps = hint.get("steps")
            example = hint.get("example")
            assert isinstance(steps, list) and len(steps) >= 2
            assert all(isinstance(step, str) for step in steps)
            assert isinstance(example, str) and example

    def test_render_config_setup_hint_is_deterministic(self) -> None:
        rendered = render_config_setup_hint("api_id")
        assert rendered.startswith("Setup help for 'api_id':")
        assert "1." in rendered
        assert "2." in rendered
        assert "Example value:" in rendered

    def test_render_config_setup_hint_handles_unknown_key(self) -> None:
        message = render_config_setup_hint("unknown_key")
        assert message == "No setup hints configured for key 'unknown_key'."
