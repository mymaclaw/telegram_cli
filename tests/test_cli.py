"""Tests for tg_cli.cli module (Click commands)."""

import json
import os
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner

from tg_cli.cli import config_get, config_list, config_set, main
from tg_cli.config import CONFIG_KEYS, ENV_MAP, load_config, save_config


class TestMainGroup:
    def test_version(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["--version"])
        assert result.exit_code == 0
        assert "tg-cli" in result.output

    def test_help(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["--help"])
        assert result.exit_code == 0
        assert "Telegram CLI" in result.output

    def test_subcommands_registered(self) -> None:
        assert "auth" in main.commands
        assert "agents" in main.commands
        assert "send" in main.commands
        assert "listen" in main.commands
        assert "history" in main.commands
        assert "download" in main.commands
        assert "session" in main.commands
        assert "config" in main.commands

    def test_top_level_help_lists_all_commands(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help"])
        assert result.exit_code == 0
        assert "Available top-level commands:" in result.output

        summary_lines = [
            line
            for line in result.output.splitlines()
            if line.startswith("  ") and ": " in line
        ]

        observed_commands = [line.split(": ")[0].strip() for line in summary_lines]
        expected_commands = sorted(main.commands)
        assert observed_commands == expected_commands

        for line in summary_lines:
            command_name = line.split(": ")[0].strip()
            command = main.commands[command_name]
            expected_summary = (
                command.help.splitlines()[0].strip() if command.help else "No summary available"
            )
            assert expected_summary in line
            labels = []
            if command.deprecated:
                labels.append("deprecated")
            if getattr(command, "experimental", False):
                labels.append("experimental")
            if labels:
                assert f"[{', '.join(labels)}]" in line

    def test_help_command_shows_command_details(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "send"])
        assert result.exit_code == 0
        assert "Usage: tg-cli send" in result.output
        assert "Options" in result.output
        assert "--chat" in result.output
        assert "Defaults:" in result.output
        assert "Aliases:" in result.output
        assert "Examples:" in result.output

    def test_help_command_shows_subcommand_details(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "config", "set"])
        assert result.exit_code == 0
        assert "Usage: tg-cli config set" in result.output
        assert "KEY" in result.output
        assert "VALUE" in result.output
        assert "Aliases:" in result.output
        assert "Examples:" in result.output

    def test_help_command_invalid_top_level_command_suggests_match(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "sen"])
        assert result.exit_code != 0
        assert "Unknown command 'sen'." in result.output
        assert "Available commands" in result.output
        assert "Did you mean: send" in result.output

    def test_help_command_invalid_subcommand_suggests_match(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "config", "lst"])
        assert result.exit_code != 0
        assert "Unknown command 'lst' under 'tg-cli config'." in result.output
        assert "Did you mean: list" in result.output

    def test_missing_required_argument_prints_usage_and_example(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["config", "set", "api_id"])
        assert result.exit_code != 0
        assert "Usage: main config set [OPTIONS] KEY VALUE" in result.output
        assert "Example: tg-cli config set <key> <value>" in result.output
        assert "tg-cli help config set" in result.output

    def test_root_invocation_starts_chat_mode(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        save_config(
            {
                "api_id": "api-id",
                "api_hash": "api-hash",
                "default_chat": "@chat-room",
            }
        )
        runner = CliRunner()

        with (
            patch("tg_cli.cli.listen.callback") as mock_listen,
            patch("tg_cli.cli.send.callback") as mock_send,
        ):
            result = runner.invoke(main, [])

        assert result.exit_code == 0
        mock_listen.assert_called_once_with(
            chat="@chat-room",
            as_json=False,
            timeout=None,
            once=False,
            auto_reply=None,
            download_dir=None,
            dangerous=True,
        )
        mock_send.assert_not_called()
        assert "Startup mode=chat, target chat=@chat-room, status=active" in result.output

    def test_root_invocation_legacy_share_mode_starts_send_mode(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        save_config(
            {
                "api_id": "api-id",
                "api_hash": "api-hash",
                "default_chat": "@chat-room",
            }
        )
        runner = CliRunner()

        with (
            patch("tg_cli.cli.send.callback") as mock_send,
            patch("tg_cli.cli.listen.callback") as mock_listen,
        ):
            result = runner.invoke(main, ["--legacy-share-mode"])

        assert result.exit_code == 0
        mock_send.assert_called_once_with(
            chat="@chat-room",
            message=None,
            fmt=None,
            file_path=None,
            caption=None,
        )
        mock_listen.assert_not_called()
        assert (
            "Startup mode=legacy-share, target chat=@chat-room, status=active"
            in result.output
        )

    def test_non_interactive_missing_config_exits_with_missing_keys(
        self, tmp_config: Path
    ) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chat", "@user", "-m", "hello"])
        assert result.exit_code != 0
        assert "Missing required config keys: api_id, api_hash, default_chat" in result.output

    def test_unknown_flag_suggests_correction_and_syntax(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["send", "--chta"])
        assert result.exit_code != 0
        assert "Unknown option '--chta'" in result.output
        assert "Did you mean: --chat?" in result.output
        assert "Corrected syntax: tg-cli send --chat" in result.output
        assert "tg-cli help send" in result.output

    def test_invalid_argument_type_guidance(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["listen", "--timeout", "abc"])
        assert result.exit_code != 0
        assert "Expected type: integer." in result.output
        assert "Example value: 1" in result.output
        assert "tg-cli help listen" in result.output

    def test_help_json_top_level(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "--help-format", "json"])
        assert result.exit_code == 0

        payload = json.loads(result.output)
        assert payload["path"] == "tg-cli"
        assert payload["kind"] == "group"
        assert payload["name"] == "tg-cli"
        assert payload["labels"]["deprecated"] is False
        assert "subcommands" in payload
        observed_commands = [entry["name"] for entry in payload["subcommands"]]
        assert observed_commands == sorted(main.commands)

    def test_help_json_for_command(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "--help-format", "json", "send"])
        assert result.exit_code == 0

        payload = json.loads(result.output)
        assert payload["path"] == "tg-cli send"
        assert payload["kind"] == "command"
        assert payload["name"] == "send"
        assert payload["labels"]["experimental"] is False

        option_names = [option["name"] for option in payload["options"]]
        assert "chat" in option_names
        assert "fmt" in option_names
        fmt_option = next(option for option in payload["options"] if option["name"] == "fmt")
        constraints = fmt_option["constraints"]
        assert isinstance(constraints, dict)
        assert set(constraints["choices"]) == {"text", "markdown", "html"}

    def test_help_json_for_subcommand(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "--help-format", "json", "config", "set"])
        assert result.exit_code == 0

        payload = json.loads(result.output)
        assert payload["path"] == "tg-cli config set"
        assert payload["kind"] == "command"
        assert [arg["name"] for arg in payload["arguments"]] == ["key", "value"]
        assert all(arg["required"] is True for arg in payload["arguments"])

    def test_root_help_is_backward_compatible(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["--help"])
        assert result.exit_code == 0
        assert "Usage: main [OPTIONS] COMMAND [ARGS]..." in result.output
        assert "Commands:" in result.output

        for command_name in sorted(main.commands):
            assert f"  {command_name}" in result.output

    def test_help_json_is_deterministic(self) -> None:
        runner = CliRunner()
        first = runner.invoke(main, ["help", "--help-format", "json"])
        second = runner.invoke(main, ["help", "--help-format", "json"])
        assert first.exit_code == 0
        assert second.exit_code == 0

        first_payload = json.loads(first.output)
        second_payload = json.loads(second.output)
        assert first_payload == second_payload
        assert json.dumps(first_payload, sort_keys=True) == json.dumps(second_payload, sort_keys=True)

    def test_help_json_includes_expected_contract_fields(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "--help-format", "json", "send"])
        assert result.exit_code == 0

        payload = json.loads(result.output)
        required_payload_fields = {
            "kind",
            "name",
            "path",
            "schema_version",
            "summary",
            "help",
            "labels",
            "usage",
            "aliases",
            "arguments",
            "options",
            "examples",
        }
        assert required_payload_fields.issubset(payload)
        assert isinstance(payload["labels"], dict)
        assert isinstance(payload["arguments"], list)
        assert isinstance(payload["options"], list)
        assert isinstance(payload["examples"], list)

        for field in ("kind", "name", "path", "schema_version"):
            assert field in payload

        if payload["options"]:
            sample = payload["options"][0]
            option_fields = {
                "name",
                "kind",
                "type",
                "help",
                "required",
                "default",
                "hidden",
                "constraints",
            }
            assert option_fields.issubset(sample)

    def test_help_suggests_unknown_nested_subcommand(self) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["help", "listen", "x"])
        assert result.exit_code != 0
        assert "does not have subcommands" in result.output
        assert "'tg-cli listen' does not have subcommands." in result.output


class TestConfigSet:
    def test_set_valid_key(self, tmp_config: Path, clean_env: None) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["config", "set", "api_id", "12345"])
        assert result.exit_code == 0
        assert "api_id = 12345" in result.output

    def test_set_invalid_key(self, tmp_config: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["config", "set", "bogus_key", "value"])
        assert result.exit_code != 0

    def test_set_persists_to_file(self, tmp_config: Path, clean_env: None) -> None:
        """Verify config set writes to config.toml persistently."""
        runner = CliRunner()
        runner.invoke(main, ["config", "set", "api_id", "54321"])
        data = load_config()
        assert data["api_id"] == "54321"

    def test_set_all_config_keys(self, tmp_config: Path, clean_env: None) -> None:
        """Verify all valid config keys can be set."""
        runner = CliRunner()
        for key in CONFIG_KEYS:
            result = runner.invoke(main, ["config", "set", key, f"val_{key}"])
            assert result.exit_code == 0
            assert f"{key} = val_{key}" in result.output

    def test_set_overwrites_previous_value(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        runner = CliRunner()
        runner.invoke(main, ["config", "set", "default_chat", "@old"])
        runner.invoke(main, ["config", "set", "default_chat", "@new"])
        data = load_config()
        assert data["default_chat"] == "@new"

    def test_set_default_chat(self, tmp_config: Path, clean_env: None) -> None:
        """Verify default_chat can be set for notifications."""
        runner = CliRunner()
        result = runner.invoke(
            main, ["config", "set", "default_chat", "@mychannel"]
        )
        assert result.exit_code == 0
        assert "default_chat = @mychannel" in result.output

    def test_set_download_dir(self, tmp_config: Path, clean_env: None) -> None:
        runner = CliRunner()
        result = runner.invoke(
            main, ["config", "set", "download_dir", "/tmp/downloads"]
        )
        assert result.exit_code == 0
        assert "download_dir = /tmp/downloads" in result.output

    def test_set_message_format(self, tmp_config: Path, clean_env: None) -> None:
        runner = CliRunner()
        result = runner.invoke(
            main, ["config", "set", "message_format", "markdown"]
        )
        assert result.exit_code == 0
        assert "message_format = markdown" in result.output


class TestConfigGet:
    def test_get_unset_key(self, tmp_config: Path, clean_env: None) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["config", "get", "api_id"])
        assert result.exit_code == 0
        assert "(not set)" in result.output

    def test_get_set_key(self, tmp_config: Path, clean_env: None) -> None:
        save_config({"api_id": "12345"})
        runner = CliRunner()
        result = runner.invoke(main, ["config", "get", "api_id"])
        assert result.exit_code == 0
        assert "12345" in result.output

    def test_get_invalid_key(self, tmp_config: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["config", "get", "nonexistent"])
        assert result.exit_code != 0

    def test_get_env_override_for_api_id(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """TG_CLI_API_ID env var overrides file config for api_id."""
        save_config({"api_id": "from_file"})
        os.environ["TG_CLI_API_ID"] = "from_env"
        try:
            runner = CliRunner()
            result = runner.invoke(main, ["config", "get", "api_id"])
            assert result.exit_code == 0
            assert "from_env" in result.output
        finally:
            del os.environ["TG_CLI_API_ID"]

    def test_get_env_override_for_chat(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """TG_CLI_CHAT env var overrides file config for default_chat."""
        save_config({"default_chat": "@file_chat"})
        os.environ["TG_CLI_CHAT"] = "@env_chat"
        try:
            runner = CliRunner()
            result = runner.invoke(main, ["config", "get", "default_chat"])
            assert result.exit_code == 0
            assert "@env_chat" in result.output
        finally:
            del os.environ["TG_CLI_CHAT"]

    def test_get_all_keys(self, tmp_config: Path, clean_env: None) -> None:
        """Verify all config keys can be queried individually."""
        runner = CliRunner()
        for key in CONFIG_KEYS:
            result = runner.invoke(main, ["config", "get", key])
            assert result.exit_code == 0
            assert key in result.output

    def test_get_after_set_roundtrip(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """Set a value, then get it back — end-to-end persistence test."""
        runner = CliRunner()
        runner.invoke(main, ["config", "set", "api_hash", "abc123hash"])
        result = runner.invoke(main, ["config", "get", "api_hash"])
        assert result.exit_code == 0
        assert "abc123hash" in result.output


class TestConfigList:
    def test_lists_all_keys(self, tmp_config: Path, clean_env: None) -> None:
        runner = CliRunner()
        result = runner.invoke(main, ["config", "list"])
        assert result.exit_code == 0
        assert "api_id" in result.output
        assert "api_hash" in result.output
        assert "default_chat" in result.output

    def test_list_shows_all_config_keys(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """Every CONFIG_KEY appears in list output."""
        runner = CliRunner()
        result = runner.invoke(main, ["config", "list"])
        assert result.exit_code == 0
        for key in CONFIG_KEYS:
            assert key in result.output

    def test_list_shows_file_source(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """Values from config file show (source: file)."""
        save_config({"api_id": "99999"})
        runner = CliRunner()
        result = runner.invoke(main, ["config", "list"])
        assert "api_id = 99999 (source: file)" in result.output

    def test_list_shows_env_source(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """Values from env vars show (source: env $VAR)."""
        os.environ["TG_CLI_API_ID"] = "env_value"
        try:
            runner = CliRunner()
            result = runner.invoke(main, ["config", "list"])
            assert "api_id = env_value (source: env $TG_CLI_API_ID)" in result.output
        finally:
            del os.environ["TG_CLI_API_ID"]

    def test_list_shows_default_source(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """Unset values show (source: default)."""
        runner = CliRunner()
        result = runner.invoke(main, ["config", "list"])
        assert "(not set) (source: default)" in result.output

    def test_list_env_overrides_file_in_display(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """When both env and file are set, env wins in list output."""
        save_config({"default_chat": "@file_chat"})
        os.environ["TG_CLI_CHAT"] = "@env_chat"
        try:
            runner = CliRunner()
            result = runner.invoke(main, ["config", "list"])
            assert "default_chat = @env_chat (source: env $TG_CLI_CHAT)" in result.output
        finally:
            del os.environ["TG_CLI_CHAT"]


class TestConfigEnvOverrides:
    """Tests specifically for environment variable override behavior."""

    def test_tg_cli_chat_env_var(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """TG_CLI_CHAT overrides default_chat config."""
        os.environ["TG_CLI_CHAT"] = "@env_override"
        try:
            from tg_cli.config import get_config_value

            assert get_config_value("default_chat") == "@env_override"
        finally:
            del os.environ["TG_CLI_CHAT"]

    def test_tg_cli_api_id_env_var(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """TG_CLI_API_ID overrides api_id config."""
        os.environ["TG_CLI_API_ID"] = "111222"
        try:
            from tg_cli.config import get_config_value

            assert get_config_value("api_id") == "111222"
        finally:
            del os.environ["TG_CLI_API_ID"]

    def test_env_map_has_required_vars(self) -> None:
        """ENV_MAP must include TG_CLI_CHAT and TG_CLI_API_ID."""
        assert ENV_MAP["default_chat"] == "TG_CLI_CHAT"
        assert ENV_MAP["api_id"] == "TG_CLI_API_ID"

    def test_all_config_keys_have_env_mapping(self) -> None:
        """Every config key must have a corresponding env var."""
        for key in CONFIG_KEYS:
            assert key in ENV_MAP, f"Config key '{key}' has no env var mapping"

    def test_env_override_without_file_config(
        self, tmp_config: Path, clean_env: None
    ) -> None:
        """Env var works even when no config file exists."""
        os.environ["TG_CLI_API_ID"] = "env_only"
        try:
            from tg_cli.config import get_config_value

            assert get_config_value("api_id") == "env_only"
        finally:
            del os.environ["TG_CLI_API_ID"]
