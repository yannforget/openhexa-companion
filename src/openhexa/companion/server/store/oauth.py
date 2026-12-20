"""OAuth state repository: registered clients, pending authorizations, codes and tokens."""

import sqlite3
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from openhexa.companion.server.policy import (
    DEFAULT_PRESET,
    Capability,
    preset_capabilities,
    serialize_capabilities,
)
from openhexa.companion.server.store._db import (
    ACCESS_TOKEN_LIFETIME,
    AUTHORIZATION_CODE_LIFETIME,
    IDLE_LIFETIME,
    LAST_USED_RESOLUTION,
    PENDING_AUTHORIZATION_LIFETIME,
    Database,
    hash_secret,
    random_secret,
    revoke_grant_rows,
)
from openhexa.companion.server.store.grants import NewWorkspace, upsert_user_workspace

# Selects an unexpired token of a grant that is neither revoked nor idle, by table.
_TOKEN_QUERIES = {
    table: f"""
        SELECT tokens.grant_id, grants.client_id, tokens.scopes, tokens.expires_at
        FROM {table} AS tokens JOIN grants USING (grant_id)
        WHERE tokens.token_hash = :token_hash AND tokens.expires_at > :now
        AND grants.revoked_at IS NULL AND grants.last_used_at > :idle_since
    """  # noqa: S608 (table names are constants)
    for table in ("access_tokens", "refresh_tokens")
}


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


class OAuthStore:
    """Stores OAuth clients, authorization requests, codes, and access/refresh tokens."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def save_client(self, client_id: str, info: str) -> None:
        """Save a client registration, given as the JSON of its client information."""
        now = int(time.time())
        with self._db.transaction() as conn:
            conn.execute("INSERT INTO clients VALUES (?, ?, ?, ?)", (client_id, info, now, now))

    def get_client(self, client_id: str) -> str | None:
        """Return the JSON of a client registration, recording that the client is in use."""
        now = int(time.time())
        with self._db.transaction() as conn:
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
        request_id = random_secret()
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO pending_authorizations VALUES (?, ?, ?, ?)",
                (
                    hash_secret(request_id),
                    client_id,
                    params,
                    int(time.time()) + PENDING_AUTHORIZATION_LIFETIME,
                ),
            )
        return request_id

    def get_pending(self, request_id: str) -> Pending | None:
        """Return an authorization request that has not expired."""
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT client_id, params FROM pending_authorizations "
                "WHERE request_hash = ? AND expires_at > ?",
                (hash_secret(request_id), int(time.time())),
            ).fetchone()
        return None if row is None else Pending(row["client_id"], row["params"])

    def delete_pending(self, request_id: str) -> None:
        """Delete an authorization request the user declined."""
        with self._db.transaction() as conn:
            conn.execute(
                "DELETE FROM pending_authorizations WHERE request_hash = ?",
                (hash_secret(request_id),),
            )

    def complete_pending(
        self,
        request_id: str,
        *,
        user_id: str,
        user_email: str,
        workspaces: Sequence[NewWorkspace],
        capabilities: Mapping[str, frozenset[Capability]] | None = None,
    ) -> str | None:
        """Create a grant for an authorization request and return a new authorization code.

        The request is consumed once. Workspace tokens replace any the user stored before
        for the same slugs. Workspaces not listed in `capabilities` get `DEFAULT_PRESET`.
        """
        now = int(time.time())
        code = random_secret()
        grant_id = str(uuid.uuid4())
        default_caps = preset_capabilities(DEFAULT_PRESET)
        with self._db.transaction() as conn:
            row = conn.execute(
                "DELETE FROM pending_authorizations WHERE request_hash = ? AND expires_at > ? "
                "RETURNING client_id, params",
                (hash_secret(request_id), now),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (grant_id, row["client_id"], user_id, user_email, now, now),
            )
            for workspace in workspaces:
                upsert_user_workspace(conn, self._db.fernet, user_id, workspace)
            conn.executemany(
                "INSERT INTO grant_workspaces (grant_id, slug, capabilities) VALUES (?, ?, ?)",
                [
                    (
                        grant_id,
                        ws.slug,
                        serialize_capabilities((capabilities or {}).get(ws.slug, default_caps)),
                    )
                    for ws in workspaces
                ],
            )
            conn.execute(
                "INSERT INTO authorization_codes VALUES (?, ?, ?, ?, NULL)",
                (hash_secret(code), grant_id, row["params"], now + AUTHORIZATION_CODE_LIFETIME),
            )
        return code

    def get_code(self, code: str) -> Code | None:
        """Return an unused authorization code of an active grant.

        A code presented a second time may have been stolen, so its grant is revoked.
        """
        now = int(time.time())
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT codes.grant_id, grants.client_id, codes.params, codes.expires_at, "
                "codes.used_at, grants.revoked_at IS NULL AND grants.last_used_at > :idle_since "
                "AS active FROM authorization_codes AS codes JOIN grants USING (grant_id) "
                "WHERE codes.code_hash = :code_hash",
                {"code_hash": hash_secret(code), "idle_since": now - IDLE_LIFETIME},
            ).fetchone()
            if row is None:
                return None
            if row["used_at"] is not None:
                revoke_grant_rows(conn, row["grant_id"], now)
                return None
        if not row["active"]:
            return None
        return Code(row["grant_id"], row["client_id"], row["params"], row["expires_at"])

    def exchange_code(self, code: str, scopes: list[str]) -> IssuedTokens | None:
        """Mark a code as used and issue the first tokens of its grant."""
        now = int(time.time())
        with self._db.transaction() as conn:
            row = conn.execute(
                "UPDATE authorization_codes SET used_at = ? "
                "WHERE code_hash = ? AND used_at IS NULL RETURNING grant_id",
                (now, hash_secret(code)),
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
        with self._db.transaction() as conn:
            row = conn.execute(
                "DELETE FROM refresh_tokens WHERE token_hash = ? RETURNING grant_id",
                (hash_secret(token),),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM access_tokens WHERE grant_id = ?", (row["grant_id"],))
            return _issue_tokens(conn, row["grant_id"], scopes, now)

    def revoke_grant(self, grant_id: str) -> None:
        """Revoke a grant and invalidate all its OAuth and CLI session tokens."""
        with self._db.transaction() as conn:
            revoke_grant_rows(conn, grant_id, int(time.time()))

    def _get_token(self, table: str, token: str) -> Token | None:
        now = int(time.time())
        with self._db.transaction() as conn:
            row = conn.execute(
                _TOKEN_QUERIES[table],
                {"token_hash": hash_secret(token), "now": now, "idle_since": now - IDLE_LIFETIME},
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE grants SET last_used_at = ? WHERE grant_id = ? AND last_used_at < ?",
                (now, row["grant_id"], now - LAST_USED_RESOLUTION),
            )
        return Token(row["grant_id"], row["client_id"], row["scopes"].split(), row["expires_at"])


def _issue_tokens(
    conn: sqlite3.Connection, grant_id: str, scopes: list[str], now: int
) -> IssuedTokens:
    access_token = random_secret()
    refresh_token = random_secret()
    joined = " ".join(scopes)
    conn.execute(
        "INSERT INTO access_tokens VALUES (?, ?, ?, ?)",
        (hash_secret(access_token), grant_id, joined, now + ACCESS_TOKEN_LIFETIME),
    )
    conn.execute(
        "INSERT INTO refresh_tokens VALUES (?, ?, ?, ?)",
        (hash_secret(refresh_token), grant_id, joined, now + IDLE_LIFETIME),
    )
    conn.execute("UPDATE grants SET last_used_at = ? WHERE grant_id = ?", (now, grant_id))
    return IssuedTokens(access_token, refresh_token, scopes)
