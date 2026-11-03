"""Fernet helpers for tokens, the TOTP secret and backups."""
import os

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

__all__ = ["encrypt_str", "decrypt_str", "encrypt_file", "decrypt_file", "InvalidToken", "fernet"]


def fernet(key: str | None = None) -> Fernet:
    if key is None:
        key = current_app.config["CC"].ENCRYPTION_KEY
    return Fernet(key.encode())


def encrypt_str(plain: str, key: str | None = None) -> bytes:
    return fernet(key).encrypt(plain.encode())


def decrypt_str(token: bytes | str, key: str | None = None) -> str:
    if isinstance(token, str):
        token = token.encode()
    return fernet(key).decrypt(token).decode()


def _write_private(path: str, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(path, 0o600)


def encrypt_file(src: str, dst: str, key: str | None = None) -> None:
    # Whole-file in memory: DB is small (single user); keeps the format plain Fernet.
    with open(src, "rb") as f:
        _write_private(dst, fernet(key).encrypt(f.read()))


def decrypt_file(src: str, dst: str, key: str | None = None) -> None:
    with open(src, "rb") as f:
        _write_private(dst, fernet(key).decrypt(f.read()))
