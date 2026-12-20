"""Shared SQLite connection, locking, hashing and token-lifetime constants for the store."""

import hashlib
import secrets
import sqlite3
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet

# Seconds a pending authorization waits for the connect page to be submitted.
PENDING_AUTHORIZATION_LIFETIME = 10 * 60
# Seconds an authorization code can be exchanged.
AUTHORIZATION_CODE_LIFETIME = 5 * 60
# Seconds an OAuth access token is valid.
ACCESS_TOKEN_LIFETIME = 60 * 60
# Seconds a grant, its refresh token and a registered client survive without use.
IDLE_LIFETIME = 30 * 24 * 60 * 60
# Seconds a browser session on the account page lasts.
SESSION_LIFETIME = 30 * 24 * 60 * 60
# Seconds a CLI session token lasts (read and write).
CLI_SESSION_LIFETIME = 2 * 60 * 60
# Seconds between updates of a "last used" time, to avoid a write on every request.
LAST_USED_RESOLUTION = 60 * 60


class Database:
    """Serialised SQLite connection and Fernet encryptor shared by store repositories."""

    def __init__(self, path: Path | str, fernet_key: bytes) -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False, autocommit=True)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA secure_delete = ON")
        self._lock = threading.Lock()
        self.fernet = Fernet(fernet_key)

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        """Run the block in one transaction, committed on success and rolled back on error."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")


def revoke_grant_rows(db: sqlite3.Connection, grant_id: str, now: int) -> None:
    """Mark a grant revoked and drop every OAuth and CLI session token issued under it."""
    db.execute(
        "UPDATE grants SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL",
        (now, grant_id),
    )
    db.execute("DELETE FROM access_tokens WHERE grant_id = ?", (grant_id,))
    db.execute("DELETE FROM refresh_tokens WHERE grant_id = ?", (grant_id,))
    db.execute(
        "UPDATE cli_sessions SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL",
        (now, grant_id),
    )


def random_secret() -> str:
    """Generate a URL-safe random token."""
    return secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    """Hash a token with SHA-256 so stored rows cannot be replayed if the DB leaks."""
    return hashlib.sha256(secret.encode()).hexdigest()
