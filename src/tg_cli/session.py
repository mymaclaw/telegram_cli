"""Session export and import for tg-cli."""

import base64
import os
from pathlib import Path

import click
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from tg_cli.client import SESSION_FILE

SESSION_PATH = Path(f"{SESSION_FILE}.session")

SECURITY_WARNING = (
    "WARNING: A Telegram session file grants full access to your account. "
    "Keep the exported file secure and never share it. "
    "Anyone with this file and the passphrase can access your Telegram account."
)

DEFAULT_SESSION_FILE = "session.enc"


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    """Derive a Fernet key from a passphrase using PBKDF2."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=600_000,
    )
    key = base64.urlsafe_b64encode(kdf.derive(passphrase.encode()))
    return key


@click.group()
def session() -> None:
    """Export and import Telegram session files."""


@session.command("export")
@click.option(
    "--output",
    default=DEFAULT_SESSION_FILE,
    type=click.Path(),
    help="Output path for encrypted session file (default: ./session.enc)",
)
def session_export(output: str) -> None:
    """Export and encrypt the current Telegram session."""
    if not SESSION_PATH.exists():
        click.echo(
            "Error: Session file not found. Run 'tg-cli auth' first.",
            err=True,
        )
        raise SystemExit(1)

    click.echo(SECURITY_WARNING)
    click.echo()

    passphrase = click.prompt("Enter a passphrase", hide_input=True)
    passphrase_confirm = click.prompt("Confirm passphrase", hide_input=True)

    if passphrase != passphrase_confirm:
        click.echo("Error: Passphrases do not match.", err=True)
        raise SystemExit(1)

    salt = os.urandom(16)
    key = _derive_key(passphrase, salt)
    fernet = Fernet(key)

    session_data = SESSION_PATH.read_bytes()
    encrypted = fernet.encrypt(session_data)

    output_path = Path(output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Write salt (16 bytes) followed by encrypted data
    output_path.write_bytes(salt + encrypted)

    click.echo(f"Session exported to {output_path}")


@session.command("import")
@click.option(
    "--input",
    "input_path",
    default=DEFAULT_SESSION_FILE,
    type=click.Path(exists=True),
    help="Path to encrypted session file (default: ./session.enc)",
)
def session_import(input_path: str) -> None:
    """Import and decrypt a Telegram session."""
    click.echo(SECURITY_WARNING)
    click.echo()

    passphrase = click.prompt("Enter passphrase", hide_input=True)

    raw = Path(input_path).read_bytes()
    if len(raw) < 17:
        click.echo("Error: Invalid encrypted session file.", err=True)
        raise SystemExit(1)

    salt = raw[:16]
    encrypted = raw[16:]

    key = _derive_key(passphrase, salt)
    fernet = Fernet(key)

    try:
        decrypted = fernet.decrypt(encrypted)
    except InvalidToken:
        click.echo(
            "Error: Wrong passphrase or corrupted file.",
            err=True,
        )
        raise SystemExit(1)

    SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    SESSION_PATH.write_bytes(decrypted)

    click.echo(f"Session imported to {SESSION_PATH}")
    click.echo("You can now use 'tg-cli send' without re-authentication.")
