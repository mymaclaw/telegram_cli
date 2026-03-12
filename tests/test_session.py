"""Tests for tg_cli.session module (encryption round-trip)."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from tg_cli.cli import main
from tg_cli.session import SECURITY_WARNING, _derive_key


class TestDeriveKey:
    def test_same_passphrase_same_salt_gives_same_key(self) -> None:
        salt = os.urandom(16)
        key1 = _derive_key("mypassphrase", salt)
        key2 = _derive_key("mypassphrase", salt)
        assert key1 == key2

    def test_different_passphrase_gives_different_key(self) -> None:
        salt = os.urandom(16)
        key1 = _derive_key("passphrase1", salt)
        key2 = _derive_key("passphrase2", salt)
        assert key1 != key2

    def test_different_salt_gives_different_key(self) -> None:
        key1 = _derive_key("same", os.urandom(16))
        key2 = _derive_key("same", os.urandom(16))
        assert key1 != key2

    def test_key_is_valid_fernet_key(self) -> None:
        from cryptography.fernet import Fernet

        salt = os.urandom(16)
        key = _derive_key("test", salt)
        # Should not raise
        fernet = Fernet(key)
        encrypted = fernet.encrypt(b"hello")
        assert fernet.decrypt(encrypted) == b"hello"


class TestSessionExportImport:
    def test_export_requires_session_file(self, tmp_config: Path) -> None:
        with patch("tg_cli.session.SESSION_PATH", tmp_config / "nonexistent.session"):
            runner = CliRunner()
            result = runner.invoke(main, ["session", "export"])
            assert result.exit_code != 0

    def test_round_trip(self, tmp_config: Path, tmp_path: Path) -> None:
        from cryptography.fernet import Fernet

        from tg_cli.session import _derive_key

        # Simulate session data
        session_data = b"fake-telegram-session-data-here"
        passphrase = "testpass123"

        # Encrypt
        salt = os.urandom(16)
        key = _derive_key(passphrase, salt)
        fernet = Fernet(key)
        encrypted = fernet.encrypt(session_data)

        enc_file = tmp_path / "session.enc"
        enc_file.write_bytes(salt + encrypted)

        # Decrypt
        raw = enc_file.read_bytes()
        read_salt = raw[:16]
        read_encrypted = raw[16:]
        read_key = _derive_key(passphrase, read_salt)
        read_fernet = Fernet(read_key)
        decrypted = read_fernet.decrypt(read_encrypted)

        assert decrypted == session_data

    def test_wrong_passphrase_fails(self, tmp_path: Path) -> None:
        from cryptography.fernet import Fernet, InvalidToken

        from tg_cli.session import _derive_key

        session_data = b"secret-session"
        salt = os.urandom(16)
        key = _derive_key("correct", salt)
        fernet = Fernet(key)
        encrypted = fernet.encrypt(session_data)

        enc_file = tmp_path / "session.enc"
        enc_file.write_bytes(salt + encrypted)

        # Try wrong passphrase
        raw = enc_file.read_bytes()
        wrong_key = _derive_key("wrong", raw[:16])
        wrong_fernet = Fernet(wrong_key)
        with pytest.raises(InvalidToken):
            wrong_fernet.decrypt(raw[16:])


class TestSessionExportCLI:
    """Tests for `tg-cli session export` CLI command."""

    def test_export_displays_security_warning(self, tmp_config: Path) -> None:
        session_file = tmp_config / "tg_cli.session"
        session_file.write_bytes(b"fake-session-data")
        output_file = tmp_config / "exported.enc"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "export", "--output", str(output_file)],
                input="mypass\nmypass\n",
            )
            assert SECURITY_WARNING in result.output

    def test_export_creates_encrypted_file(self, tmp_config: Path) -> None:
        session_file = tmp_config / "tg_cli.session"
        session_file.write_bytes(b"fake-session-data")
        output_file = tmp_config / "exported.enc"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "export", "--output", str(output_file)],
                input="mypass\nmypass\n",
            )
            assert result.exit_code == 0
            assert output_file.exists()
            # File should have salt (16 bytes) + encrypted data
            raw = output_file.read_bytes()
            assert len(raw) > 16

    def test_export_passphrase_mismatch_error(self, tmp_config: Path) -> None:
        session_file = tmp_config / "tg_cli.session"
        session_file.write_bytes(b"fake-session-data")
        output_file = tmp_config / "exported.enc"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "export", "--output", str(output_file)],
                input="pass1\npass2\n",
            )
            assert result.exit_code != 0
            assert "do not match" in result.output

    def test_export_missing_session_error(self, tmp_config: Path) -> None:
        with patch("tg_cli.session.SESSION_PATH", tmp_config / "nonexistent.session"):
            runner = CliRunner()
            result = runner.invoke(main, ["session", "export"])
            assert result.exit_code != 0
            assert "Session file not found" in result.output

    def test_export_output_contains_salt_prefix(self, tmp_config: Path) -> None:
        session_data = b"test-session-content"
        session_file = tmp_config / "tg_cli.session"
        session_file.write_bytes(session_data)
        output_file = tmp_config / "exported.enc"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "export", "--output", str(output_file)],
                input="testpass\ntestpass\n",
            )
            assert result.exit_code == 0
            raw = output_file.read_bytes()
            # First 16 bytes are the salt
            salt = raw[:16]
            assert len(salt) == 16
            # Remaining bytes are Fernet-encrypted data (gAAAA prefix in base64)
            encrypted = raw[16:]
            assert len(encrypted) > 0

    def test_export_success_message(self, tmp_config: Path) -> None:
        session_file = tmp_config / "tg_cli.session"
        session_file.write_bytes(b"session-data")
        output_file = tmp_config / "exported.enc"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "export", "--output", str(output_file)],
                input="pass\npass\n",
            )
            assert result.exit_code == 0
            assert "Session exported to" in result.output

    def test_export_defaults_to_local_session_file(self, tmp_config: Path) -> None:
        runner = CliRunner()

        with runner.isolated_filesystem(temp_dir=str(tmp_config)):
            with patch("tg_cli.session.SESSION_PATH", Path("tg_cli.session")):
                Path("tg_cli.session").write_bytes(b"session-data")
                result = runner.invoke(
                    main,
                    ["session", "export"],
                    input="pass\npass\n",
                )
                assert result.exit_code == 0
                output_file = Path("session.enc")
                assert output_file.exists()
                assert len(output_file.read_bytes()) > 16


class TestSessionImportCLI:
    """Tests for `tg-cli session import` CLI command."""

    def _create_encrypted_file(
        self, session_data: bytes, passphrase: str, output_path: Path
    ) -> None:
        """Helper to create an encrypted session file."""
        from cryptography.fernet import Fernet

        salt = os.urandom(16)
        key = _derive_key(passphrase, salt)
        fernet = Fernet(key)
        encrypted = fernet.encrypt(session_data)
        output_path.write_bytes(salt + encrypted)

    def test_import_displays_security_warning(self, tmp_config: Path) -> None:
        enc_file = tmp_config / "session.enc"
        self._create_encrypted_file(b"session-data", "mypass", enc_file)
        session_file = tmp_config / "tg_cli.session"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "import", "--input", str(enc_file)],
                input="mypass\n",
            )
            assert SECURITY_WARNING in result.output

    def test_import_restores_session_file(self, tmp_config: Path) -> None:
        original_data = b"original-telegram-session-data"
        enc_file = tmp_config / "session.enc"
        self._create_encrypted_file(original_data, "testpass", enc_file)
        session_file = tmp_config / "tg_cli.session"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "import", "--input", str(enc_file)],
                input="testpass\n",
            )
            assert result.exit_code == 0
            assert session_file.exists()
            assert session_file.read_bytes() == original_data

    def test_import_wrong_passphrase_error(self, tmp_config: Path) -> None:
        enc_file = tmp_config / "session.enc"
        self._create_encrypted_file(b"session-data", "correct", enc_file)
        session_file = tmp_config / "tg_cli.session"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "import", "--input", str(enc_file)],
                input="wrong\n",
            )
            assert result.exit_code != 0
            assert "Wrong passphrase" in result.output

    def test_import_invalid_file_too_short(self, tmp_config: Path) -> None:
        enc_file = tmp_config / "session.enc"
        enc_file.write_bytes(b"tooshort")
        session_file = tmp_config / "tg_cli.session"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "import", "--input", str(enc_file)],
                input="anypass\n",
            )
            assert result.exit_code != 0
            assert "Invalid encrypted session file" in result.output

    def test_import_usable_without_reauth_message(self, tmp_config: Path) -> None:
        enc_file = tmp_config / "session.enc"
        self._create_encrypted_file(b"session-data", "pass", enc_file)
        session_file = tmp_config / "tg_cli.session"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "import", "--input", str(enc_file)],
                input="pass\n",
            )
            assert result.exit_code == 0
            assert "without re-authentication" in result.output

    def test_import_creates_parent_directory(self, tmp_config: Path) -> None:
        enc_file = tmp_config / "session.enc"
        self._create_encrypted_file(b"session-data", "pass", enc_file)
        # Point to a session file in a non-existent subdirectory
        session_file = tmp_config / "subdir" / "tg_cli.session"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()
            result = runner.invoke(
                main,
                ["session", "import", "--input", str(enc_file)],
                input="pass\n",
            )
            assert result.exit_code == 0
            assert session_file.exists()

    def test_import_defaults_from_local_session_file(self, tmp_config: Path) -> None:
        runner = CliRunner()

        with runner.isolated_filesystem(temp_dir=str(tmp_config)):
            passphrase = "pass"
            from cryptography.fernet import Fernet

            encrypted_input = Path("session.enc")
            # Create a local encrypted session payload in the cwd used by CliRunner.
            salt = os.urandom(16)
            key = _derive_key(passphrase, salt)
            encrypted_input.write_bytes(salt + Fernet(key).encrypt(b"session-data"))

            with patch("tg_cli.session.SESSION_PATH", Path("tg_cli.session")):
                result = runner.invoke(
                    main,
                    ["session", "import"],
                    input=f"{passphrase}\n",
                )
                assert result.exit_code == 0
                assert Path("tg_cli.session").exists()
                assert Path("tg_cli.session").read_bytes() == b"session-data"


class TestSessionCLIRoundTrip:
    """End-to-end test: export then import via CLI."""

    def test_full_cli_round_trip(self, tmp_config: Path) -> None:
        original_data = b"real-telegram-session-bytes-here"
        session_file = tmp_config / "tg_cli.session"
        session_file.write_bytes(original_data)
        enc_file = tmp_config / "roundtrip.enc"

        with patch("tg_cli.session.SESSION_PATH", session_file):
            runner = CliRunner()

            # Export
            result = runner.invoke(
                main,
                ["session", "export", "--output", str(enc_file)],
                input="roundtrip-pass\nroundtrip-pass\n",
            )
            assert result.exit_code == 0
            assert enc_file.exists()

            # Delete session to simulate transfer
            session_file.unlink()
            assert not session_file.exists()

            # Import
            result = runner.invoke(
                main,
                ["session", "import", "--input", str(enc_file)],
                input="roundtrip-pass\n",
            )
            assert result.exit_code == 0
            assert session_file.exists()
            assert session_file.read_bytes() == original_data
