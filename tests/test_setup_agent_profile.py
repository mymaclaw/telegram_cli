"""Tests for scripts/setup-agent-profile.sh generated wrapper behavior."""

import json
import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SETUP_SCRIPT = REPO_ROOT / "scripts" / "setup-agent-profile.sh"


def _write_fake_cli(fake_cli_path: Path, call_log_path: Path) -> None:
    fake_cli_path.write_text(
        """#!/usr/bin/env bash
set -euo pipefail

python3 - "$CALL_LOG" "$HOME" "$@" <<'PY'
import json
import sys

log_file = sys.argv[1]
home_value = sys.argv[2]
argv = sys.argv[3:]
with open(log_file, "a", encoding="utf-8") as fp:
    fp.write(json.dumps({"home": home_value, "args": argv}) + "\\n")
PY
""",
        encoding="utf-8",
    )
    fake_cli_path.chmod(0o755)

    # Ensure log file exists for deterministic reads.
    call_log_path.write_text("", encoding="utf-8")


def _run_setup_script(
    home_dir: Path, fake_cli_path: Path, agent_home: Path, wrapper_path: Path, call_log_path: Path
) -> None:
    env = os.environ.copy()
    env["HOME"] = str(home_dir)
    env["CALL_LOG"] = str(call_log_path)

    subprocess.run(
        [
            str(SETUP_SCRIPT),
            "planner",
            "--label",
            "planner",
            "--cli",
            str(fake_cli_path),
            "--home",
            str(agent_home),
            "--wrapper",
            str(wrapper_path),
        ],
        cwd=str(REPO_ROOT),
        env=env,
        check=True,
    )


def _load_calls(call_log_path: Path) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for line in call_log_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entries.append(json.loads(line))
    return entries


def test_generated_wrapper_sends_text_with_header(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True)
    agent_home = tmp_path / "agent-home"
    wrapper_path = tmp_path / "bin" / "tg-agent-planner"
    fake_cli_path = tmp_path / "fake-tg-cli-v2"
    call_log_path = tmp_path / "calls.log"

    _write_fake_cli(fake_cli_path, call_log_path)
    _run_setup_script(home_dir, fake_cli_path, agent_home, wrapper_path, call_log_path)

    env = os.environ.copy()
    env["CALL_LOG"] = str(call_log_path)
    subprocess.run([str(wrapper_path), "planner", "online"], env=env, check=True)

    calls = _load_calls(call_log_path)
    assert len(calls) == 1

    call = calls[0]
    assert call["home"] == str(agent_home)
    assert call["args"] == [
        "send",
        "--message",
        "[chat: planner | planner | fake-tg-cli-v2]\nplanner online",
    ]


def test_generated_wrapper_sends_file_only_with_header_caption(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True)
    agent_home = tmp_path / "agent-home"
    wrapper_path = tmp_path / "bin" / "tg-agent-planner"
    fake_cli_path = tmp_path / "fake-tg-cli-v2"
    call_log_path = tmp_path / "calls.log"
    payload_file = tmp_path / "report.pdf"
    payload_file.write_text("fake payload", encoding="utf-8")

    _write_fake_cli(fake_cli_path, call_log_path)
    _run_setup_script(home_dir, fake_cli_path, agent_home, wrapper_path, call_log_path)

    env = os.environ.copy()
    env["CALL_LOG"] = str(call_log_path)
    subprocess.run([str(wrapper_path), "--file", str(payload_file)], env=env, check=True)

    calls = _load_calls(call_log_path)
    assert len(calls) == 1

    call = calls[0]
    assert call["home"] == str(agent_home)
    assert call["args"] == [
        "send",
        "--file",
        str(payload_file),
        "--caption",
        "[chat: planner | planner | fake-tg-cli-v2]",
    ]


def test_generated_wrapper_sends_file_and_text_with_chat_override(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True)
    agent_home = tmp_path / "agent-home"
    wrapper_path = tmp_path / "bin" / "tg-agent-planner"
    fake_cli_path = tmp_path / "fake-tg-cli-v2"
    call_log_path = tmp_path / "calls.log"
    payload_file = tmp_path / "trace.log"
    payload_file.write_text("trace payload", encoding="utf-8")

    _write_fake_cli(fake_cli_path, call_log_path)
    _run_setup_script(home_dir, fake_cli_path, agent_home, wrapper_path, call_log_path)

    env = os.environ.copy()
    env["CALL_LOG"] = str(call_log_path)
    subprocess.run(
        [
            str(wrapper_path),
            "--chat",
            "@target",
            "--file",
            str(payload_file),
            "--caption",
            "Daily report",
            "--message",
            "Attached logs",
        ],
        env=env,
        check=True,
    )

    calls = _load_calls(call_log_path)
    assert len(calls) == 1

    call = calls[0]
    assert call["home"] == str(agent_home)
    assert call["args"] == [
        "send",
        "--chat",
        "@target",
        "--file",
        str(payload_file),
        "--message",
        "[chat: planner | planner | fake-tg-cli-v2]\nAttached logs",
        "--caption",
        "Daily report",
    ]
