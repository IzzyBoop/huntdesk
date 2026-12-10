"""The user's own Claude API key, kept in the system's password store (the Keychain on a Mac,
Credential Locker on Windows, Secret Service on Linux). It never goes in the database, the log,
backups, or exports, and Hunt Desk never shows it back: only its last four characters."""

from __future__ import annotations

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE = "Hunt Desk"
ACCOUNT = "anthropic-api-key"
PREFIX = "sk-ant-"
MAX_KEY_LENGTH = 300


class KeyStoreError(Exception):
    """The password store couldn't be used. The message is safe to show."""


def clean_key(text: str) -> str:
    """The key as pasted, without surrounding spaces. Raises ValueError if it can't be one."""
    key = text.strip()
    if not key.startswith(PREFIX) or len(key) > MAX_KEY_LENGTH or any(c.isspace() for c in key):
        raise ValueError("That doesn\u2019t look like a Claude API key. Keys start with sk-ant-.")
    return key


def ending(key: str) -> str:
    return key[-4:]


def saved_key() -> str | None:
    try:
        return keyring.get_password(SERVICE, ACCOUNT) or None
    except KeyringError as exc:
        raise KeyStoreError(_explain(exc, "read")) from exc


def save_key(key: str) -> None:
    try:
        keyring.set_password(SERVICE, ACCOUNT, key)
    except KeyringError as exc:
        raise KeyStoreError(_explain(exc, "save")) from exc


def forget_key() -> None:
    try:
        keyring.delete_password(SERVICE, ACCOUNT)
    except PasswordDeleteError:
        pass  # Nothing saved.
    except KeyringError as exc:
        raise KeyStoreError(_explain(exc, "remove")) from exc


def _explain(exc: KeyringError, doing: str) -> str:
    # The library's own message can name the backend but never holds the key.
    return (
        f"Hunt Desk couldn\u2019t {doing} the key in this computer\u2019s password store "
        f"({type(exc).__name__}). You can set ANTHROPIC_API_KEY instead."
    )
