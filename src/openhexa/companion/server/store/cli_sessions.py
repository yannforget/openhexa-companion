"""Short-lived, workspace-pinned, capability-scoped CLI session tokens."""

import time
import uuid
from collections.abc import Collection
from dataclasses import dataclass, field

from openhexa.companion.server.policy import (
    Capability,
    parse_capabilities,
    serialize_capabilities,
)
from openhexa.companion.server.store._db import (
    IDLE_LIFETIME,
    Database,
    hash_secret,
    random_secret,
)


@dataclass(frozen=True)
class IssuedCliSession:
    """A newly minted CLI session, with its clear-text bearer token for the caller."""

    session_id: str
    token: str = field(repr=False)
    workspace: str
    capabilities: frozenset[Capability]
    expires_at: int


@dataclass(frozen=True)
class CliSessionAuth:
    """Live authentication state resolved for an incoming GraphQL proxy request.

    `capabilities` is already intersected with the grant's current ceiling, so lowering
    a preset on `/account` takes effect immediately on active sessions.
    """

    session_id: str
    grant_id: str
    workspace: str
    capabilities: frozenset[Capability]
    openhexa_token: str = field(repr=False)
    token_rejected: bool


@dataclass(frozen=True)
class ActiveCliSession:
    """An active CLI session shown on the account page."""

    session_id: str
    grant_id: str
    client_info: str
    workspace: str
    capabilities: frozenset[Capability]
    created_at: int
    expires_at: int


class CliSessionStore:
    """Mints, authenticates, lists and revokes short-lived CLI proxy sessions."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create(
        self,
        *,
        grant_id: str,
        workspace: str,
        capabilities: Collection[Capability],
        lifetime: int,
    ) -> IssuedCliSession:
        """Mint a hashed CLI session bound to `grant_id` and `workspace`."""
        now = int(time.time())
        session_id = str(uuid.uuid4())
        token = f"hcs_{random_secret()}"
        expires_at = now + lifetime
        frozen = frozenset(capabilities)
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO cli_sessions "
                "(session_id, token_hash, grant_id, slug, capabilities, created_at, expires_at, "
                "revoked_at) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    session_id,
                    hash_secret(token),
                    grant_id,
                    workspace,
                    serialize_capabilities(frozen),
                    now,
                    expires_at,
                ),
            )
        return IssuedCliSession(
            session_id=session_id,
            token=token,
            workspace=workspace,
            capabilities=frozen,
            expires_at=expires_at,
        )

    def authenticate(self, token: str) -> CliSessionAuth | None:
        """Resolve an active CLI session token against its grant, ceiling and workspace token."""
        now = int(time.time())
        with self._db.transaction() as conn:
            row = conn.execute(
                """
                SELECT
                    cs.session_id,
                    cs.grant_id,
                    cs.slug,
                    cs.capabilities AS session_caps,
                    gw.capabilities AS grant_caps,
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
                (hash_secret(token), now, now - IDLE_LIFETIME),
            ).fetchone()
        if row is None:
            return None
        effective = parse_capabilities(row["session_caps"]) & parse_capabilities(row["grant_caps"])
        if not effective:
            return None
        openhexa_token = self._db.fernet.decrypt(row["openhexa_token"]).decode()
        return CliSessionAuth(
            session_id=row["session_id"],
            grant_id=row["grant_id"],
            workspace=row["slug"],
            capabilities=effective,
            openhexa_token=openhexa_token,
            token_rejected=row["rejected_at"] is not None,
        )

    def list_for_user(self, user_id: str) -> list[ActiveCliSession]:
        """List unexpired, unrevoked CLI sessions belonging to `user_id`, newest first."""
        now = int(time.time())
        with self._db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT
                    cs.session_id,
                    cs.grant_id,
                    c.info AS client_info,
                    cs.slug,
                    cs.capabilities AS session_caps,
                    gw.capabilities AS grant_caps,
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
                capabilities=(
                    parse_capabilities(row["session_caps"]) & parse_capabilities(row["grant_caps"])
                ),
                created_at=row["created_at"],
                expires_at=row["expires_at"],
            )
            for row in rows
        ]

    def revoke_for_user(self, user_id: str, session_id: str) -> bool:
        """Revoke one active CLI session of `user_id`; `False` if not found."""
        now = int(time.time())
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE cli_sessions SET revoked_at = ? "
                "WHERE session_id = ? AND revoked_at IS NULL "
                "AND grant_id IN (SELECT grant_id FROM grants WHERE user_id = ?)",
                (now, session_id, user_id),
            )
            return cursor.rowcount > 0

    def revoke_all_for_user(self, user_id: str) -> int:
        """Revoke every active CLI session owned by `user_id`, returning how many stopped."""
        now = int(time.time())
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE cli_sessions SET revoked_at = ? "
                "WHERE revoked_at IS NULL "
                "AND grant_id IN (SELECT grant_id FROM grants WHERE user_id = ?)",
                (now, user_id),
            )
            return cursor.rowcount
