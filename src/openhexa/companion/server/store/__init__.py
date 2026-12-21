"""SQLite store facade composing OAuth, grants/workspaces and CLI session repositories.

Secrets issued by the service (request IDs, codes, tokens, session IDs) are stored only
as SHA-256 hashes. OpenHEXA workspace tokens are encrypted at rest with Fernet.
"""

import time
from pathlib import Path

from openhexa.companion.server.store._db import (
    ACCESS_TOKEN_LIFETIME,
    AUTHORIZATION_CODE_LIFETIME,
    CLI_SESSION_LIFETIME,
    IDLE_LIFETIME,
    PENDING_AUTHORIZATION_LIFETIME,
    SESSION_LIFETIME,
    Database,
)
from openhexa.companion.server.store.cli_sessions import (
    ActiveCliSession,
    CliSessionAuth,
    CliSessionStore,
    IssuedCliSession,
)
from openhexa.companion.server.store.grants import (
    GrantStore,
    GrantWorkspace,
    NewWorkspace,
    Session,
    StoredWorkspace,
    UserGrant,
    WorkspaceAccess,
)
from openhexa.companion.server.store.oauth import (
    Code,
    IssuedTokens,
    OAuthStore,
    Pending,
    Token,
)
from openhexa.companion.server.store.schema import init_schema


class Store:
    """Reads and writes the service's state in one SQLite database.

    Safe to share between threads: operations are serialised on a single lock.
    """

    def __init__(self, path: Path | str, fernet_key: bytes) -> None:
        """Open the database at `path`, creating or migrating its tables if needed."""
        self._db = Database(path, fernet_key)
        with self._db.transaction() as conn:
            init_schema(conn)
        self.oauth = OAuthStore(self._db)
        self.grants = GrantStore(self._db)
        self.cli_sessions = CliSessionStore(self._db)

    def close(self) -> None:
        self._db.close()

    def purge(self) -> None:
        """Delete expired requests, codes, tokens and sessions, and idle grants and clients."""
        now = int(time.time())
        idle_since = now - IDLE_LIFETIME
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM pending_authorizations WHERE expires_at <= ?", (now,))
            conn.execute("DELETE FROM authorization_codes WHERE expires_at <= ?", (now,))
            conn.execute("DELETE FROM access_tokens WHERE expires_at <= ?", (now,))
            conn.execute("DELETE FROM refresh_tokens WHERE expires_at <= ?", (now,))
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            conn.execute(
                "DELETE FROM cli_sessions WHERE expires_at <= ? OR revoked_at IS NOT NULL",
                (now,),
            )
            conn.execute(
                "DELETE FROM grants WHERE revoked_at IS NOT NULL OR last_used_at <= ?",
                (idle_since,),
            )
            conn.execute("DELETE FROM clients WHERE last_used_at <= ?", (idle_since,))
            # Tokens are kept only while a grant or an account session of their user may use them.
            conn.execute(
                "DELETE FROM user_workspaces WHERE user_id NOT IN (SELECT user_id FROM grants) "
                "AND user_id NOT IN (SELECT user_id FROM sessions)"
            )


__all__ = [
    "ACCESS_TOKEN_LIFETIME",
    "AUTHORIZATION_CODE_LIFETIME",
    "CLI_SESSION_LIFETIME",
    "IDLE_LIFETIME",
    "PENDING_AUTHORIZATION_LIFETIME",
    "SESSION_LIFETIME",
    "ActiveCliSession",
    "CliSessionAuth",
    "CliSessionStore",
    "Code",
    "GrantStore",
    "GrantWorkspace",
    "IssuedCliSession",
    "IssuedTokens",
    "NewWorkspace",
    "OAuthStore",
    "Pending",
    "Session",
    "Store",
    "StoredWorkspace",
    "Token",
    "UserGrant",
    "WorkspaceAccess",
]
