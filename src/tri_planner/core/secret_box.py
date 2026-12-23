"""Encryption for secrets the athlete enters in Settings (the Garmin key, later the intervals.icu key).

Secrets are encrypted with Fernet (AES-128-CBC with an HMAC-SHA256 tag, from ``cryptography``) under a key
derived from a server secret the database never sees: ``TRI_PLANNER_SECRET_KEY``, or the contents of the file
named by ``TRI_PLANNER_SECRET_KEY_FILE``. Without that secret, secrets can't be saved. The database keeps only
the ciphertext and the last 4 characters, which is all a page ever shows.
"""

from __future__ import annotations

import base64
import os
from collections.abc import Mapping
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SECRET_KEY_ENV = "TRI_PLANNER_SECRET_KEY"
SECRET_KEY_FILE_ENV = "TRI_PLANNER_SECRET_KEY_FILE"
# Shorter secrets are refused: the key is derived from this value, so it has to carry the entropy itself.
MIN_SECRET_LENGTH = 32
_INFO = b"tri-planner secret box v1"


class SecretError(Exception):
    """The server secret is missing or wrong, or a stored secret can't be read with it."""


class SecretBox:
    def __init__(self, server_secret: str) -> None:
        server_secret = server_secret.strip()
        if len(server_secret) < MIN_SECRET_LENGTH:
            raise SecretError(f"{SECRET_KEY_ENV} must be at least {MIN_SECRET_LENGTH} characters.")
        derived = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(server_secret.encode())
        self._fernet = Fernet(base64.urlsafe_b64encode(derived))

    def __repr__(self) -> str:
        return "SecretBox(...)"

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode()
        except (InvalidToken, ValueError) as e:
            raise SecretError(f"A saved secret can't be read: {SECRET_KEY_ENV} has changed since it was saved.") from e


def secret_box_from_env(env: Mapping[str, str] | None = None) -> SecretBox | None:
    """The box for this server, or None when no secret is configured."""
    env = os.environ if env is None else env
    value = env.get(SECRET_KEY_ENV)
    if not value and env.get(SECRET_KEY_FILE_ENV):
        try:
            value = Path(env[SECRET_KEY_FILE_ENV]).read_text(encoding="utf-8")
        except OSError as e:
            raise SecretError(f"{SECRET_KEY_FILE_ENV} names a file that can't be read.") from e
    if not value or not value.strip():
        return None
    return SecretBox(value)


def last4(secret: str) -> str:
    return secret.strip()[-4:]
