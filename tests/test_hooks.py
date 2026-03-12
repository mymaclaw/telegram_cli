"""Tests for hook scripts."""

import os
import subprocess
from pathlib import Path

HOOKS_DIR = Path(__file__).parent.parent / "hooks"


class TestNotifyCompleteHook:
    """Tests for hooks/notify-complete.sh."""

    hook = HOOKS_DIR / "notify-complete.sh"

    def test_script_exists(self) -> None:
        assert self.hook.exists()

    def test_script_is_executable(self) -> None:
        assert os.access(self.hook, os.X_OK)

    def test_script_has_valid_bash_syntax(self) -> None:
        result = subprocess.run(
            ["bash", "-n", str(self.hook)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_script_has_shebang(self) -> None:
        content = self.hook.read_text()
        assert content.startswith("#!/usr/bin/env bash")

    def test_script_always_exits_zero(self) -> None:
        content = self.hook.read_text()
        assert "exit 0" in content

    def test_script_runs_tg_cli_in_background(self) -> None:
        content = self.hook.read_text()
        # Should run tg-cli send in a subshell background so it's non-blocking
        assert "&)" in content

    def test_script_uses_markdown_format(self) -> None:
        content = self.hook.read_text()
        assert "--format markdown" in content

    def test_script_sends_via_tg_cli_send(self) -> None:
        content = self.hook.read_text()
        assert "tg-cli send" in content

    def test_script_includes_timestamp(self) -> None:
        content = self.hook.read_text()
        assert "TIMESTAMP" in content

    def test_script_accepts_custom_message(self) -> None:
        content = self.hook.read_text()
        # Uses $1 with a default fallback
        assert "${1:-" in content


class TestListenReplyHook:
    """Tests for hooks/listen-reply.sh."""

    hook = HOOKS_DIR / "listen-reply.sh"

    def test_script_exists(self) -> None:
        assert self.hook.exists()

    def test_script_is_executable(self) -> None:
        assert os.access(self.hook, os.X_OK)

    def test_script_has_valid_bash_syntax(self) -> None:
        result = subprocess.run(
            ["bash", "-n", str(self.hook)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"Syntax error: {result.stderr}"

    def test_script_has_shebang(self) -> None:
        content = self.hook.read_text()
        assert content.startswith("#!/usr/bin/env bash")

    def test_script_always_exits_zero(self) -> None:
        content = self.hook.read_text()
        assert "exit 0" in content

    def test_script_uses_listen_once(self) -> None:
        content = self.hook.read_text()
        assert "tg-cli listen" in content
        assert "--once" in content

    def test_script_supports_timeout(self) -> None:
        content = self.hook.read_text()
        assert "--timeout" in content

    def test_script_default_timeout_300(self) -> None:
        content = self.hook.read_text()
        # Default timeout is 300 seconds
        assert "300" in content
        assert "TG_CLI_REPLY_TIMEOUT" in content

    def test_script_sends_notification_before_listening(self) -> None:
        content = self.hook.read_text()
        # Notification send should come before listen
        send_pos = content.index("tg-cli send")
        listen_pos = content.index("tg-cli listen")
        assert send_pos < listen_pos

    def test_script_sends_notification_in_foreground(self) -> None:
        content = self.hook.read_text()
        # The send line should NOT be in a background subshell — it must
        # complete before listen starts
        lines = content.splitlines()
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("tg-cli send") or stripped.startswith("(tg-cli send"):
                # Should not end with & (background)
                assert not stripped.rstrip(")").rstrip().endswith("&"), (
                    "tg-cli send must run in foreground"
                )

    def test_script_accepts_custom_message(self) -> None:
        content = self.hook.read_text()
        assert "${1:-" in content

    def test_script_uses_markdown_format(self) -> None:
        content = self.hook.read_text()
        assert "--format markdown" in content

    def test_script_outputs_reply_to_stdout(self) -> None:
        content = self.hook.read_text()
        # tg-cli listen outputs to stdout by default; only stderr should be
        # redirected so the reply text reaches Claude Code
        lines = content.splitlines()
        for line in lines:
            stripped = line.strip()
            if "tg-cli listen" in stripped:
                # stdout must not be redirected to /dev/null
                assert ">/dev/null" not in stripped or "2>/dev/null" in stripped

    def test_script_exits_cleanly_on_timeout(self) -> None:
        content = self.hook.read_text()
        # The listen command has || true so it exits 0 even on timeout
        assert "|| true" in content
