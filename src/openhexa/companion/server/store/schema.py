"""SQLite schema and versioned migrations for the companion server store."""

import sqlite3

from openhexa.companion.server.policy import (
    DEFAULT_PRESET,
    preset_capabilities,
    serialize_capabilities,
)

# Current SQLite `PRAGMA user_version`.
SCHEMA_VERSION = 1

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
    capabilities TEXT NOT NULL,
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
    capabilities TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    revoked_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_cli_sessions_grant ON cli_sessions (grant_id);
"""


def init_schema(db: sqlite3.Connection) -> None:
    """Create tables if needed and migrate older companion databases to `SCHEMA_VERSION`."""
    version = int(db.execute("PRAGMA user_version").fetchone()[0])
    if version == 0 and _table_exists(db, "grant_workspaces"):
        _migrate_v0_to_v1(db)
    db.executescript(SCHEMA)
    if version < SCHEMA_VERSION:
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _table_exists(db: sqlite3.Connection, name: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _migrate_v0_to_v1(db: sqlite3.Connection) -> None:
    """Add `capabilities` to pre-existing `grant_workspaces` rows using `DEFAULT_PRESET`."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(grant_workspaces)")}
    if "capabilities" not in columns:
        default_caps = serialize_capabilities(preset_capabilities(DEFAULT_PRESET))
        db.execute(
            "ALTER TABLE grant_workspaces ADD COLUMN capabilities TEXT NOT NULL DEFAULT ?",
            (default_caps,),
        )
