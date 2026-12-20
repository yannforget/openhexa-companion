"""User workspaces, grants, per-workspace capability ceilings and account sessions."""

import sqlite3
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from cryptography.fernet import Fernet

from openhexa.companion.server.policy import (
    Capability,
    parse_capabilities,
    serialize_capabilities,
)
from openhexa.companion.server.store._db import (
    IDLE_LIFETIME,
    SESSION_LIFETIME,
    Database,
    hash_secret,
    random_secret,
    revoke_grant_rows,
)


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
    """A workspace reachable through a grant, with its capability ceiling."""

    slug: str
    name: str
    token_rejected: bool
    capabilities: frozenset[Capability]


@dataclass(frozen=True)
class WorkspaceAccess:
    """Decrypted token and capability ceiling a grant holds for one workspace."""

    token: str = field(repr=False)
    token_rejected: bool
    capabilities: frozenset[Capability]


@dataclass(frozen=True)
class Session:
    """A browser session of the account page."""

    user_id: str
    user_email: str


@dataclass(frozen=True)
class UserGrant:
    """An active client grant owned by a user, with per-workspace capability ceilings."""

    grant_id: str
    client_info: str
    created_at: int
    last_used_at: int
    workspaces: dict[str, frozenset[Capability]]


class GrantStore:
    """Reads and updates user workspace tokens, grants, ceilings and account sessions."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def grant_workspaces(self, grant_id: str) -> list[GrantWorkspace]:
        """List the workspaces of a grant, ordered by slug."""
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT slug, name, rejected_at, capabilities FROM grant_workspaces "
                "JOIN grants USING (grant_id) JOIN user_workspaces USING (user_id, slug) "
                "WHERE grant_id = ? ORDER BY slug",
                (grant_id,),
            ).fetchall()
        return [
            GrantWorkspace(
                slug=row["slug"],
                name=row["name"],
                token_rejected=row["rejected_at"] is not None,
                capabilities=parse_capabilities(row["capabilities"]),
            )
            for row in rows
        ]

    def workspace_access(self, grant_id: str, slug: str) -> WorkspaceAccess | None:
        """Return the decrypted token and ceiling for `slug` under an active `grant_id`."""
        now = int(time.time())
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT token, rejected_at, capabilities FROM grant_workspaces "
                "JOIN grants USING (grant_id) JOIN user_workspaces USING (user_id, slug) "
                "WHERE grant_id = ? AND slug = ? "
                "AND grants.revoked_at IS NULL AND grants.last_used_at > ?",
                (grant_id, slug, now - IDLE_LIFETIME),
            ).fetchone()
        if row is None:
            return None
        token = self._db.fernet.decrypt(row["token"]).decode()
        return WorkspaceAccess(
            token=token,
            token_rejected=row["rejected_at"] is not None,
            capabilities=parse_capabilities(row["capabilities"]),
        )

    def set_token_rejected(self, grant_id: str, slug: str, rejected: bool) -> None:
        """Record whether OpenHEXA rejected the token of a workspace reached through a grant."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE user_workspaces SET rejected_at = ? WHERE slug = ? "
                "AND user_id = (SELECT user_id FROM grants WHERE grant_id = ?)",
                (int(time.time()) if rejected else None, slug, grant_id),
            )

    def create_session(self, user_id: str, user_email: str) -> str:
        """Start an account session and return its clear-text ID."""
        session_id = random_secret()
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?)",
                (hash_secret(session_id), user_id, user_email, int(time.time()) + SESSION_LIFETIME),
            )
        return session_id

    def get_session(self, session_id: str) -> Session | None:
        """Return an account session that has not expired."""
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT user_id, user_email FROM sessions "
                "WHERE session_hash = ? AND expires_at > ?",
                (hash_secret(session_id), int(time.time())),
            ).fetchone()
        return None if row is None else Session(row["user_id"], row["user_email"])

    def delete_session(self, session_id: str) -> None:
        with self._db.transaction() as conn:
            conn.execute("DELETE FROM sessions WHERE session_hash = ?", (hash_secret(session_id),))

    def save_workspace(self, user_id: str, workspace: NewWorkspace) -> None:
        """Store a user's token for a workspace, replacing any previous token in every grant."""
        with self._db.transaction() as conn:
            upsert_user_workspace(conn, self._db.fernet, user_id, workspace)

    def user_workspaces(self, user_id: str) -> list[StoredWorkspace]:
        """List the workspaces whose token the user stored, ordered by slug."""
        with self._db.transaction() as conn:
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
        with self._db.transaction() as conn:
            grants = conn.execute(
                "SELECT grant_id, clients.info, grants.created_at, grants.last_used_at "
                "FROM grants JOIN clients USING (client_id) WHERE user_id = ? "
                "AND revoked_at IS NULL AND grants.last_used_at > ? "
                "ORDER BY grants.created_at DESC, grants.rowid DESC",
                (user_id, now - IDLE_LIFETIME),
            ).fetchall()
            links = conn.execute(
                "SELECT grant_id, slug, capabilities FROM grant_workspaces "
                "JOIN grants USING (grant_id) WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        by_grant: dict[str, dict[str, frozenset[Capability]]] = {}
        for link in links:
            by_grant.setdefault(link["grant_id"], {})[link["slug"]] = parse_capabilities(
                link["capabilities"]
            )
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
        grant_ids: Collection[str],
        slugs: Collection[str],
        access: Mapping[tuple[str, str], frozenset[Capability]],
    ) -> None:
        """Set workspace access and capability ceilings for the given grants and workspaces.

        Only `(grant_id, slug)` pairs within `grant_ids x slugs` owned by `user_id` change.
        Pairs omitted from `access` (or mapped to an empty capability set) lose access.
        """
        now = int(time.time())
        with self._db.transaction() as conn:
            owned_grants = {
                row["grant_id"]
                for row in conn.execute(
                    "SELECT grant_id FROM grants WHERE user_id = ? AND revoked_at IS NULL "
                    "AND last_used_at > ?",
                    (user_id, now - IDLE_LIFETIME),
                )
            }
            owned_slugs = {
                row["slug"]
                for row in conn.execute(
                    "SELECT slug FROM user_workspaces WHERE user_id = ?", (user_id,)
                )
            }
            pairs = [
                (grant_id, slug)
                for grant_id in set(grant_ids) & owned_grants
                for slug in set(slugs) & owned_slugs
            ]
            to_delete = [pair for pair in pairs if not access.get(pair)]
            to_upsert = [
                (grant_id, slug, serialize_capabilities(access[(grant_id, slug)]))
                for grant_id, slug in pairs
                if access.get((grant_id, slug))
            ]
            conn.executemany(
                "DELETE FROM grant_workspaces WHERE grant_id = ? AND slug = ?", to_delete
            )
            conn.executemany(
                "INSERT INTO grant_workspaces (grant_id, slug, capabilities) VALUES (?, ?, ?) "
                "ON CONFLICT (grant_id, slug) DO UPDATE SET capabilities = excluded.capabilities",
                to_upsert,
            )

    def forget_workspace(self, user_id: str, slug: str) -> None:
        """Delete a user's token for a workspace, revoking access and CLI sessions for it."""
        now = int(time.time())
        with self._db.transaction() as conn:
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
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT 1 FROM grants WHERE grant_id = ? AND user_id = ? AND revoked_at IS NULL",
                (grant_id, user_id),
            ).fetchone()
            if row is None:
                return False
            revoke_grant_rows(conn, grant_id, now)
        return True


def upsert_user_workspace(
    conn: sqlite3.Connection, fernet: Fernet, user_id: str, workspace: NewWorkspace
) -> None:
    """Encrypt and store a user's OpenHEXA workspace token."""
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
