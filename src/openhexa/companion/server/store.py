"""SQLite store for OAuth state, workspace tokens, permission levels and CLI sessions.

All server state lives in one SQLite database (serialized with a lock):

  clients, pending_authorizations, authorization_codes, access_tokens, refresh_tokens
      ──▶ OAuth 2.1 flow state (secrets stored only as SHA-256 hashes)
  grants, grant_workspaces, user_workspaces
      ──▶ per-client workspace access levels + Fernet-encrypted OpenHEXA tokens
  sessions
      ──▶ browser sessions for the `/account` web UI (hashed IDs)
  cli_sessions
      ──▶ short-lived `hcs_*` bearer tokens for the `/graphql/` CLI proxy (hashed)
"""

import hashlib
import secrets
import sqlite3
import threading
import time
import uuid
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet

from openhexa.companion.server.config import DEFAULT_LEVEL, Level

PENDING_AUTHORIZATION_LIFETIME = 10 * 60
AUTHORIZATION_CODE_LIFETIME = 5 * 60
ACCESS_TOKEN_LIFETIME = 60 * 60
IDLE_LIFETIME = 30 * 24 * 60 * 60
SESSION_LIFETIME = 30 * 24 * 60 * 60
CLI_SESSION_LIFETIME = 2 * 60 * 60
# Long enough to find a workspace token when the browser is signed out of Companion.
SECRET_REQUEST_LIFETIME = 10 * 60
# Seconds between updates of a "last used" time, to avoid a write on every request.
LAST_USED_RESOLUTION = 60 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    client_id TEXT PRIMARY KEY,
    info TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_used_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_authorizations (
    request_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL REFERENCES clients ON DELETE CASCADE,
    params TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS grants (
    grant_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL REFERENCES clients ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    user_email TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_used_at INTEGER NOT NULL,
    revoked_at INTEGER
);
CREATE TABLE IF NOT EXISTS user_workspaces (
    user_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    token TEXT NOT NULL,
    rejected_at INTEGER,
    PRIMARY KEY (user_id, slug)
);
CREATE TABLE IF NOT EXISTS grant_workspaces (
    grant_id TEXT NOT NULL REFERENCES grants ON DELETE CASCADE,
    slug TEXT NOT NULL,
    level TEXT NOT NULL,
    PRIMARY KEY (grant_id, slug)
);
CREATE TABLE IF NOT EXISTS authorization_codes (
    code_hash TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants ON DELETE CASCADE,
    params TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    used_at INTEGER
);
CREATE TABLE IF NOT EXISTS access_tokens (
    token_hash TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants ON DELETE CASCADE,
    scopes TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    session_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    user_email TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS refresh_tokens (
    token_hash TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants ON DELETE CASCADE,
    scopes TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cli_sessions (
    session_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    grant_id TEXT NOT NULL REFERENCES grants ON DELETE CASCADE,
    slug TEXT NOT NULL,
    level TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    revoked_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_cli_sessions_grant ON cli_sessions (grant_id);
CREATE TABLE IF NOT EXISTS secret_requests (
    request_hash TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants ON DELETE CASCADE,
    slug TEXT NOT NULL,
    connection_slug TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    consumed_at INTEGER
);
"""


@dataclass(frozen=True)
class Pending:
    """An authorization request waiting for the user to submit the connect page."""

    client_id: str
    params: str


@dataclass(frozen=True)
class Code:
    """An unused authorization code."""

    grant_id: str
    client_id: str
    params: str
    expires_at: int


@dataclass(frozen=True)
class Token:
    """A valid OAuth access or refresh token of an active grant."""

    grant_id: str
    client_id: str
    scopes: list[str]
    expires_at: int


@dataclass(frozen=True)
class IssuedTokens:
    """A new OAuth access token and refresh token, in clear text for the client."""

    access_token: str
    refresh_token: str
    scopes: list[str]


@dataclass(frozen=True)
class NewWorkspace:
    """A workspace whose token OpenHEXA accepted, to store for its user."""

    slug: str
    name: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class StoredWorkspace:
    """A workspace whose token a user gave the companion."""

    slug: str
    name: str
    token_rejected: bool


@dataclass(frozen=True)
class GrantWorkspace:
    """A workspace reachable through a grant, with its permission level."""

    slug: str
    name: str
    token_rejected: bool
    level: Level


@dataclass(frozen=True)
class WorkspaceAccess:
    """Decrypted token and permission level a grant holds for one workspace."""

    token: str = field(repr=False)
    token_rejected: bool
    level: Level


@dataclass(frozen=True)
class Session:
    """A browser session of the account page."""

    user_id: str
    user_email: str


@dataclass(frozen=True)
class UserGrant:
    """An active client grant owned by a user, with per-workspace permission levels."""

    grant_id: str
    client_info: str
    created_at: int
    last_used_at: int
    workspaces: dict[str, Level]


@dataclass(frozen=True)
class IssuedCliSession:
    """A newly minted CLI session, with its clear-text bearer token for the caller."""

    session_id: str
    token: str = field(repr=False)
    workspace: str
    level: Level
    expires_at: int


@dataclass(frozen=True)
class CliSessionAuth:
    """Live authentication state resolved for an incoming GraphQL proxy request.

    `level` is already capped at the grant's current workspace level, so lowering a
    preset on `/account` takes effect immediately on active sessions.
    """

    session_id: str
    grant_id: str
    workspace: str
    level: Level
    openhexa_token: str = field(repr=False)
    token_rejected: bool


@dataclass(frozen=True)
class ActiveCliSession:
    """An active CLI session shown on the account page."""

    session_id: str
    grant_id: str
    client_info: str
    workspace: str
    level: Level
    created_at: int
    expires_at: int


@dataclass(frozen=True)
class SecretRequestInfo:
    """Pending or decided one-time connection secret approval request."""

    client_info: str
    workspace: str
    connection: str
    status: str
    expires_at: int


@dataclass(frozen=True)
class ConsumedSecretRequest:
    """Approved connection secret request, with decrypted OpenHEXA token hidden from `repr`."""

    workspace: str
    connection: str
    openhexa_token: str = field(repr=False)


class Store:
    """Reads and writes all companion server state in one SQLite database.

    Safe to share between threads: operations are serialised on a single lock.
    """

    def __init__(self, path: Path | str, fernet_key: bytes) -> None:
        """Open the database at `path`, creating or migrating its tables if needed."""
        self._conn = sqlite3.connect(path, check_same_thread=False, autocommit=True)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA secure_delete = ON")
        self._lock = threading.Lock()
        self._fernet = Fernet(fernet_key)
        with self._transaction() as conn:
            conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def save_client(self, client_id: str, info: str) -> None:
        """Save a client registration, given as the JSON of its client information."""
        now = int(time.time())
        with self._transaction() as conn:
            conn.execute("INSERT INTO clients VALUES (?, ?, ?, ?)", (client_id, info, now, now))

    def get_client(self, client_id: str) -> str | None:
        """Return the JSON of a client registration, recording that the client is in use."""
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT info FROM clients WHERE client_id = ?", (client_id,)
            ).fetchone()
            conn.execute(
                "UPDATE clients SET last_used_at = ? WHERE client_id = ? AND last_used_at < ?",
                (now, client_id, now - LAST_USED_RESOLUTION),
            )
        return None if row is None else row["info"]

    def create_pending(self, client_id: str, params: str) -> str:
        """Save an authorization request and return the random ID that identifies it."""
        request_id = _random_secret()
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO pending_authorizations VALUES (?, ?, ?, ?)",
                (
                    _hash_secret(request_id),
                    client_id,
                    params,
                    int(time.time()) + PENDING_AUTHORIZATION_LIFETIME,
                ),
            )
        return request_id

    def get_pending(self, request_id: str) -> Pending | None:
        """Return an authorization request that has not expired."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT client_id, params FROM pending_authorizations "
                "WHERE request_hash = ? AND expires_at > ?",
                (_hash_secret(request_id), int(time.time())),
            ).fetchone()
        return None if row is None else Pending(row["client_id"], row["params"])

    def delete_pending(self, request_id: str) -> None:
        """Delete an authorization request the user declined."""
        with self._transaction() as conn:
            conn.execute(
                "DELETE FROM pending_authorizations WHERE request_hash = ?",
                (_hash_secret(request_id),),
            )

    def complete_pending(
        self,
        request_id: str,
        *,
        user_id: str,
        user_email: str,
        workspaces: Sequence[NewWorkspace],
        reused_workspaces: Sequence[str] = (),
        levels: Mapping[str, Level] | None = None,
    ) -> str | None:
        """Create a grant for an authorization request and return a new authorization code.

        The request is consumed once. Workspace tokens replace any the user stored before
        for the same slugs; `reused_workspaces` links slugs already saved for `user_id`
        without replacing their tokens. Workspaces omitted from `levels` receive
        `DEFAULT_LEVEL`.
        """
        now = int(time.time())
        code = _random_secret()
        grant_id = str(uuid.uuid4())
        with self._transaction() as conn:
            if reused_workspaces:
                owned = {
                    row["slug"]
                    for row in conn.execute(
                        "SELECT slug FROM user_workspaces WHERE user_id = ?", (user_id,)
                    )
                }
                missing = [slug for slug in reused_workspaces if slug not in owned]
                if missing:
                    raise ValueError(f"Unknown saved workspaces: {', '.join(missing)}")
            row = conn.execute(
                "DELETE FROM pending_authorizations WHERE request_hash = ? AND expires_at > ? "
                "RETURNING client_id, params",
                (_hash_secret(request_id), now),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (grant_id, row["client_id"], user_id, user_email, now, now),
            )
            for workspace in workspaces:
                _upsert_user_workspace(conn, self._fernet, user_id, workspace)
            all_slugs = [ws.slug for ws in workspaces] + list(reused_workspaces)
            conn.executemany(
                "INSERT INTO grant_workspaces (grant_id, slug, level) VALUES (?, ?, ?)",
                [
                    (grant_id, slug, (levels or {}).get(slug, DEFAULT_LEVEL).value)
                    for slug in all_slugs
                ],
            )
            conn.execute(
                "INSERT INTO authorization_codes VALUES (?, ?, ?, ?, NULL)",
                (_hash_secret(code), grant_id, row["params"], now + AUTHORIZATION_CODE_LIFETIME),
            )
        return code

    def get_code(self, code: str) -> Code | None:
        """Return an unused authorization code of an active grant.

        A code presented a second time may have been stolen, so its grant is revoked.
        """
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT codes.grant_id, grants.client_id, codes.params, codes.expires_at, "
                "codes.used_at, grants.revoked_at IS NULL AND grants.last_used_at > :idle_since "
                "AS active FROM authorization_codes AS codes JOIN grants USING (grant_id) "
                "WHERE codes.code_hash = :code_hash",
                {"code_hash": _hash_secret(code), "idle_since": now - IDLE_LIFETIME},
            ).fetchone()
            if row is None:
                return None
            if row["used_at"] is not None:
                _revoke_grant_rows(conn, row["grant_id"], now)
                return None
        if not row["active"]:
            return None
        return Code(row["grant_id"], row["client_id"], row["params"], row["expires_at"])

    def exchange_code(self, code: str, scopes: list[str]) -> IssuedTokens | None:
        """Mark a code as used and issue the first tokens of its grant."""
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                "UPDATE authorization_codes SET used_at = ? "
                "WHERE code_hash = ? AND used_at IS NULL RETURNING grant_id",
                (now, _hash_secret(code)),
            ).fetchone()
            if row is None:
                return None
            return _issue_tokens(conn, row["grant_id"], scopes, now)

    def get_access_token(self, token: str) -> Token | None:
        """Return a valid access token, recording that its grant is in use."""
        return self._get_token("access_tokens", token)

    def get_refresh_token(self, token: str) -> Token | None:
        """Return a valid refresh token of an active grant."""
        return self._get_token("refresh_tokens", token)

    def rotate_refresh_token(self, token: str, scopes: list[str]) -> IssuedTokens | None:
        """Replace a refresh token and the grant's access tokens with new ones."""
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                "DELETE FROM refresh_tokens WHERE token_hash = ? RETURNING grant_id",
                (_hash_secret(token),),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM access_tokens WHERE grant_id = ?", (row["grant_id"],))
            return _issue_tokens(conn, row["grant_id"], scopes, now)

    def revoke_grant(self, grant_id: str) -> None:
        """Revoke a grant and invalidate all its OAuth and CLI session tokens."""
        with self._transaction() as conn:
            _revoke_grant_rows(conn, grant_id, int(time.time()))

    def grant_workspaces(self, grant_id: str) -> list[GrantWorkspace]:
        """List the workspaces of a grant, ordered by slug."""
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT slug, name, rejected_at, level FROM grant_workspaces "
                "JOIN grants USING (grant_id) JOIN user_workspaces USING (user_id, slug) "
                "WHERE grant_id = ? ORDER BY slug",
                (grant_id,),
            ).fetchall()
        return [
            GrantWorkspace(
                slug=row["slug"],
                name=row["name"],
                token_rejected=row["rejected_at"] is not None,
                level=Level(row["level"]),
            )
            for row in rows
        ]

    def workspace_access(self, grant_id: str, slug: str) -> WorkspaceAccess | None:
        """Return the decrypted token and level for `slug` under an active `grant_id`."""
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT token, rejected_at, level FROM grant_workspaces "
                "JOIN grants USING (grant_id) JOIN user_workspaces USING (user_id, slug) "
                "WHERE grant_id = ? AND slug = ? "
                "AND grants.revoked_at IS NULL AND grants.last_used_at > ?",
                (grant_id, slug, now - IDLE_LIFETIME),
            ).fetchone()
        if row is None:
            return None
        return WorkspaceAccess(
            token=self._fernet.decrypt(row["token"]).decode(),
            token_rejected=row["rejected_at"] is not None,
            level=Level(row["level"]),
        )

    def set_token_rejected(self, grant_id: str, slug: str, rejected: bool) -> None:
        """Record whether OpenHEXA rejected the token of a workspace reached through a grant."""
        with self._transaction() as conn:
            conn.execute(
                "UPDATE user_workspaces SET rejected_at = ? WHERE slug = ? "
                "AND user_id = (SELECT user_id FROM grants WHERE grant_id = ?)",
                (int(time.time()) if rejected else None, slug, grant_id),
            )

    def create_session(self, user_id: str, user_email: str) -> str:
        """Start an account session and return its clear-text ID."""
        session_id = _random_secret()
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?)",
                (
                    _hash_secret(session_id),
                    user_id,
                    user_email,
                    int(time.time()) + SESSION_LIFETIME,
                ),
            )
        return session_id

    def get_session(self, session_id: str) -> Session | None:
        """Return an account session that has not expired."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT user_id, user_email FROM sessions "
                "WHERE session_hash = ? AND expires_at > ?",
                (_hash_secret(session_id), int(time.time())),
            ).fetchone()
        return None if row is None else Session(row["user_id"], row["user_email"])

    def delete_session(self, session_id: str) -> None:
        with self._transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE session_hash = ?", (_hash_secret(session_id),))

    def save_workspace(self, user_id: str, workspace: NewWorkspace) -> None:
        """Store a user's token for a workspace, replacing any previous token in every grant."""
        with self._transaction() as conn:
            _upsert_user_workspace(conn, self._fernet, user_id, workspace)

    def user_workspaces(self, user_id: str) -> list[StoredWorkspace]:
        """List the workspaces whose token the user stored, ordered by slug."""
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT slug, name, rejected_at FROM user_workspaces "
                "WHERE user_id = ? ORDER BY slug",
                (user_id,),
            ).fetchall()
        return [
            StoredWorkspace(row["slug"], row["name"], row["rejected_at"] is not None)
            for row in rows
        ]

    def user_grants(self, user_id: str) -> list[UserGrant]:
        """List the user's active grants, newest first."""
        now = int(time.time())
        with self._transaction() as conn:
            grants = conn.execute(
                "SELECT grant_id, clients.info, grants.created_at, grants.last_used_at "
                "FROM grants JOIN clients USING (client_id) WHERE user_id = ? "
                "AND revoked_at IS NULL AND grants.last_used_at > ? "
                "ORDER BY grants.created_at DESC, grants.rowid DESC",
                (user_id, now - IDLE_LIFETIME),
            ).fetchall()
            links = conn.execute(
                "SELECT grant_id, slug, level FROM grant_workspaces "
                "JOIN grants USING (grant_id) WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        by_grant: dict[str, dict[str, Level]] = {}
        for link in links:
            by_grant.setdefault(link["grant_id"], {})[link["slug"]] = Level(link["level"])
        return [
            UserGrant(
                grant_id=row["grant_id"],
                client_info=row["info"],
                created_at=row["created_at"],
                last_used_at=row["last_used_at"],
                workspaces=by_grant.get(row["grant_id"], {}),
            )
            for row in grants
        ]

    def set_grant_workspaces(
        self,
        user_id: str,
        grant_id: str,
        workspaces: Mapping[str, Level | None],
    ) -> None:
        """Update workspace access levels for one active grant owned by `user_id`.

        Only slugs owned by `user_id` change; mapping a slug to `None` revokes access.
        """
        now = int(time.time())
        with self._transaction() as conn:
            grant = conn.execute(
                "SELECT 1 FROM grants WHERE grant_id = ? AND user_id = ? "
                "AND revoked_at IS NULL AND last_used_at > ?",
                (grant_id, user_id, now - IDLE_LIFETIME),
            ).fetchone()
            if grant is None:
                return
            owned_slugs = {
                row["slug"]
                for row in conn.execute(
                    "SELECT slug FROM user_workspaces WHERE user_id = ?", (user_id,)
                )
            }
            to_delete = [
                (grant_id, slug)
                for slug, level in workspaces.items()
                if slug in owned_slugs and level is None
            ]
            to_upsert = [
                (grant_id, slug, level.value)
                for slug, level in workspaces.items()
                if slug in owned_slugs and level is not None
            ]
            conn.executemany(
                "DELETE FROM grant_workspaces WHERE grant_id = ? AND slug = ?", to_delete
            )
            conn.executemany(
                "INSERT INTO grant_workspaces (grant_id, slug, level) VALUES (?, ?, ?) "
                "ON CONFLICT (grant_id, slug) DO UPDATE SET level = excluded.level",
                to_upsert,
            )

    def forget_workspace(self, user_id: str, slug: str) -> None:
        """Delete a user's token for a workspace, revoking access and CLI sessions for it."""
        now = int(time.time())
        with self._transaction() as conn:
            conn.execute(
                "UPDATE cli_sessions SET revoked_at = ? WHERE slug = ? AND revoked_at IS NULL "
                "AND grant_id IN (SELECT grant_id FROM grants WHERE user_id = ?)",
                (now, slug, user_id),
            )
            conn.execute(
                "DELETE FROM grant_workspaces WHERE slug = ? "
                "AND grant_id IN (SELECT grant_id FROM grants WHERE user_id = ?)",
                (slug, user_id),
            )
            conn.execute(
                "DELETE FROM user_workspaces WHERE user_id = ? AND slug = ?", (user_id, slug)
            )

    def revoke_user_grant(self, user_id: str, grant_id: str) -> bool:
        """Revoke a grant of `user_id`; `False` if the user has no such active grant."""
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM grants WHERE grant_id = ? AND user_id = ? AND revoked_at IS NULL",
                (grant_id, user_id),
            ).fetchone()
            if row is None:
                return False
            _revoke_grant_rows(conn, grant_id, now)
        return True

    # Short-lived CLI proxy sessions.

    def create_cli_session(
        self,
        *,
        grant_id: str,
        workspace: str,
        level: Level,
        lifetime: int = CLI_SESSION_LIFETIME,
    ) -> IssuedCliSession:
        """Mint a hashed CLI session bound to `grant_id` and `workspace`."""
        now = int(time.time())
        session_id = str(uuid.uuid4())
        token = f"hcs_{_random_secret()}"
        expires_at = now + lifetime
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO cli_sessions "
                "(session_id, token_hash, grant_id, slug, level, created_at, expires_at, "
                "revoked_at) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    session_id,
                    _hash_secret(token),
                    grant_id,
                    workspace,
                    level.value,
                    now,
                    expires_at,
                ),
            )
        return IssuedCliSession(
            session_id=session_id,
            token=token,
            workspace=workspace,
            level=level,
            expires_at=expires_at,
        )

    def authenticate_cli_session(self, token: str) -> CliSessionAuth | None:
        """Resolve an active CLI session token against its grant, level and workspace token."""
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                """
                SELECT
                    cs.session_id,
                    cs.grant_id,
                    cs.slug,
                    cs.level AS session_level,
                    gw.level AS grant_level,
                    uw.token AS openhexa_token,
                    uw.rejected_at
                FROM cli_sessions AS cs
                JOIN grants AS g USING (grant_id)
                JOIN grant_workspaces AS gw ON gw.grant_id = cs.grant_id AND gw.slug = cs.slug
                JOIN user_workspaces AS uw ON uw.user_id = g.user_id AND uw.slug = cs.slug
                WHERE cs.token_hash = ?
                  AND cs.revoked_at IS NULL
                  AND cs.expires_at > ?
                  AND g.revoked_at IS NULL
                  AND g.last_used_at > ?
                """,
                (_hash_secret(token), now, now - IDLE_LIFETIME),
            ).fetchone()
        if row is None:
            return None
        return CliSessionAuth(
            session_id=row["session_id"],
            grant_id=row["grant_id"],
            workspace=row["slug"],
            level=min(Level(row["session_level"]), Level(row["grant_level"])),
            openhexa_token=self._fernet.decrypt(row["openhexa_token"]).decode(),
            token_rejected=row["rejected_at"] is not None,
        )

    def list_cli_sessions(self, user_id: str) -> list[ActiveCliSession]:
        """List unexpired, unrevoked CLI sessions belonging to `user_id`, newest first."""
        now = int(time.time())
        with self._transaction() as conn:
            rows = conn.execute(
                """
                SELECT
                    cs.session_id,
                    cs.grant_id,
                    c.info AS client_info,
                    cs.slug,
                    cs.level AS session_level,
                    gw.level AS grant_level,
                    cs.created_at,
                    cs.expires_at
                FROM cli_sessions AS cs
                JOIN grants AS g USING (grant_id)
                JOIN clients AS c USING (client_id)
                JOIN grant_workspaces AS gw ON gw.grant_id = cs.grant_id AND gw.slug = cs.slug
                WHERE g.user_id = ?
                  AND g.revoked_at IS NULL
                  AND g.last_used_at > ?
                  AND cs.revoked_at IS NULL
                  AND cs.expires_at > ?
                ORDER BY cs.created_at DESC, cs.rowid DESC
                """,
                (user_id, now - IDLE_LIFETIME, now),
            ).fetchall()
        return [
            ActiveCliSession(
                session_id=row["session_id"],
                grant_id=row["grant_id"],
                client_info=row["client_info"],
                workspace=row["slug"],
                level=min(Level(row["session_level"]), Level(row["grant_level"])),
                created_at=row["created_at"],
                expires_at=row["expires_at"],
            )
            for row in rows
        ]

    def revoke_cli_session(self, user_id: str, session_id: str) -> bool:
        """Revoke one active CLI session of `user_id`; `False` if not found."""
        now = int(time.time())
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE cli_sessions SET revoked_at = ? "
                "WHERE session_id = ? AND revoked_at IS NULL "
                "AND grant_id IN (SELECT grant_id FROM grants WHERE user_id = ?)",
                (now, session_id, user_id),
            )
            return cursor.rowcount > 0

    def revoke_grant_cli_session(self, grant_id: str, session_id: str) -> bool:
        """Revoke one active CLI session issued under `grant_id`; `False` if not found."""
        now = int(time.time())
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE cli_sessions SET revoked_at = ? "
                "WHERE session_id = ? AND grant_id = ? AND revoked_at IS NULL",
                (now, session_id, grant_id),
            )
            return cursor.rowcount > 0

    def revoke_all_cli_sessions(self, user_id: str) -> int:
        """Revoke every active CLI session owned by `user_id`, returning how many stopped."""
        now = int(time.time())
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE cli_sessions SET revoked_at = ? "
                "WHERE revoked_at IS NULL "
                "AND grant_id IN (SELECT grant_id FROM grants WHERE user_id = ?)",
                (now, user_id),
            )
            return cursor.rowcount

    # One-time browser-approved connection secret requests.

    def create_secret_request(self, grant_id: str, workspace: str, connection: str) -> str:
        """Create a pending approval request for reading one connection's secrets."""
        now = int(time.time())
        request_id = _random_secret()
        with self._transaction() as conn:
            conn.execute(
                "DELETE FROM secret_requests WHERE expires_at <= ? OR consumed_at IS NOT NULL",
                (now,),
            )
            conn.execute(
                "INSERT INTO secret_requests "
                "(request_hash, grant_id, slug, connection_slug, status, created_at, expires_at, "
                "consumed_at) VALUES (?, ?, ?, ?, 'pending', ?, ?, NULL)",
                (
                    _hash_secret(request_id),
                    grant_id,
                    workspace,
                    connection,
                    now,
                    now + SECRET_REQUEST_LIFETIME,
                ),
            )
        return request_id

    def get_secret_request_for_user(
        self, request_id: str, user_id: str
    ) -> SecretRequestInfo | None:
        """Return an unexpired, unconsumed secret request belonging to `user_id`."""
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT c.info AS client_info, sr.slug, sr.connection_slug, sr.status, sr.expires_at "
                "FROM secret_requests AS sr "
                "JOIN grants AS g USING (grant_id) "
                "JOIN clients AS c USING (client_id) "
                "WHERE sr.request_hash = ? AND g.user_id = ? "
                "AND g.revoked_at IS NULL AND g.last_used_at > ? "
                "AND sr.expires_at > ? AND sr.consumed_at IS NULL",
                (_hash_secret(request_id), user_id, now - IDLE_LIFETIME, now),
            ).fetchone()
        if row is None:
            return None
        return SecretRequestInfo(
            client_info=row["client_info"],
            workspace=row["slug"],
            connection=row["connection_slug"],
            status=row["status"],
            expires_at=row["expires_at"],
        )

    def decide_secret_request(self, request_id: str, user_id: str, *, approved: bool) -> bool:
        """Approve or deny a pending secret request owned by `user_id`."""
        now = int(time.time())
        status = "approved" if approved else "denied"
        with self._transaction() as conn:
            cursor = conn.execute(
                "UPDATE secret_requests SET status = ? "
                "WHERE request_hash = ? AND status = 'pending' AND expires_at > ? "
                "AND consumed_at IS NULL "
                "AND grant_id IN (SELECT grant_id FROM grants WHERE user_id = ? "
                "AND revoked_at IS NULL AND last_used_at > ?)",
                (status, _hash_secret(request_id), now, user_id, now - IDLE_LIFETIME),
            )
            return cursor.rowcount > 0

    def poll_secret_request(
        self, request_id: str, grant_id: str
    ) -> tuple[str, ConsumedSecretRequest | None]:
        """Check status of a secret request; atomically consume and return token once approved."""
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT sr.slug, sr.connection_slug, sr.status, sr.expires_at, sr.consumed_at, "
                "uw.token AS openhexa_token "
                "FROM secret_requests AS sr "
                "JOIN grants AS g USING (grant_id) "
                "JOIN grant_workspaces AS gw ON gw.grant_id = sr.grant_id AND gw.slug = sr.slug "
                "JOIN user_workspaces AS uw ON uw.user_id = g.user_id AND uw.slug = sr.slug "
                "WHERE sr.request_hash = ? AND sr.grant_id = ? "
                "AND g.revoked_at IS NULL AND g.last_used_at > ?",
                (_hash_secret(request_id), grant_id, now - IDLE_LIFETIME),
            ).fetchone()
            if row is None or row["expires_at"] <= now or row["consumed_at"] is not None:
                return "expired", None
            if row["status"] != "approved":
                return str(row["status"]), None
            conn.execute(
                "UPDATE secret_requests SET consumed_at = ? WHERE request_hash = ?",
                (now, _hash_secret(request_id)),
            )
            consumed = ConsumedSecretRequest(
                workspace=row["slug"],
                connection=row["connection_slug"],
                openhexa_token=self._fernet.decrypt(row["openhexa_token"]).decode(),
            )
            return "approved", consumed

    def purge(self) -> None:
        """Delete expired requests, codes, tokens and sessions, and idle grants and clients."""
        now = int(time.time())
        idle_since = now - IDLE_LIFETIME
        with self._transaction() as conn:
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
                "DELETE FROM secret_requests WHERE expires_at <= ? OR consumed_at IS NOT NULL",
                (now,),
            )
            conn.execute(
                "DELETE FROM grants WHERE revoked_at IS NOT NULL OR last_used_at <= ?",
                (idle_since,),
            )
            conn.execute("DELETE FROM clients WHERE last_used_at <= ?", (idle_since,))
            # Keep tokens only while a grant or an account session of their user may use them.
            conn.execute(
                "DELETE FROM user_workspaces WHERE user_id NOT IN (SELECT user_id FROM grants) "
                "AND user_id NOT IN (SELECT user_id FROM sessions)"
            )

    @contextmanager
    def _transaction(self) -> Generator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _get_token(self, table: str, token: str) -> Token | None:
        now = int(time.time())
        with self._transaction() as conn:
            row = conn.execute(
                _TOKEN_QUERIES[table],
                {"token_hash": _hash_secret(token), "now": now, "idle_since": now - IDLE_LIFETIME},
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE grants SET last_used_at = ? WHERE grant_id = ? AND last_used_at < ?",
                (now, row["grant_id"], now - LAST_USED_RESOLUTION),
            )
        return Token(row["grant_id"], row["client_id"], row["scopes"].split(), row["expires_at"])


# Selects an unexpired token of an active grant, keyed by table name.
_TOKEN_QUERIES = {
    table: f"""
        SELECT tokens.grant_id, grants.client_id, tokens.scopes, tokens.expires_at
        FROM {table} AS tokens JOIN grants USING (grant_id)
        WHERE tokens.token_hash = :token_hash AND tokens.expires_at > :now
        AND grants.revoked_at IS NULL AND grants.last_used_at > :idle_since
    """
    for table in ("access_tokens", "refresh_tokens")
}


def _upsert_user_workspace(
    conn: sqlite3.Connection, fernet: Fernet, user_id: str, workspace: NewWorkspace
) -> None:
    conn.execute(
        "INSERT INTO user_workspaces VALUES (?, ?, ?, ?, NULL) "
        "ON CONFLICT (user_id, slug) DO UPDATE SET name = excluded.name, "
        "token = excluded.token, rejected_at = NULL",
        (
            user_id,
            workspace.slug,
            workspace.name,
            fernet.encrypt(workspace.token.encode()).decode(),
        ),
    )


def _issue_tokens(
    conn: sqlite3.Connection, grant_id: str, scopes: list[str], now: int
) -> IssuedTokens:
    access_token = _random_secret()
    refresh_token = _random_secret()
    joined = " ".join(scopes)
    conn.execute(
        "INSERT INTO access_tokens VALUES (?, ?, ?, ?)",
        (_hash_secret(access_token), grant_id, joined, now + ACCESS_TOKEN_LIFETIME),
    )
    conn.execute(
        "INSERT INTO refresh_tokens VALUES (?, ?, ?, ?)",
        (_hash_secret(refresh_token), grant_id, joined, now + IDLE_LIFETIME),
    )
    conn.execute("UPDATE grants SET last_used_at = ? WHERE grant_id = ?", (now, grant_id))
    return IssuedTokens(access_token, refresh_token, scopes)


def _revoke_grant_rows(conn: sqlite3.Connection, grant_id: str, now: int) -> None:
    conn.execute(
        "UPDATE grants SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL",
        (now, grant_id),
    )
    conn.execute("DELETE FROM access_tokens WHERE grant_id = ?", (grant_id,))
    conn.execute("DELETE FROM refresh_tokens WHERE grant_id = ?", (grant_id,))
    conn.execute(
        "UPDATE cli_sessions SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL",
        (now, grant_id),
    )


def _random_secret() -> str:
    return secrets.token_urlsafe(32)


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()
