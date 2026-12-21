"""The PostgreSQL database and saved Data Studio queries of a workspace."""

import builtins
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from openhexa.companion.transport import (
    APIError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
    Transport,
    format_options,
    workspace_not_found,
)

CREDENTIALS_FIELDS = """
  host
  port
  dbName
  username
  password
  url
"""

CREDENTIALS_QUERY = f"""
query DatabaseCredentials($workspace: String!) {{
  workspace(slug: $workspace) {{
    database {{
      credentials {{ {CREDENTIALS_FIELDS} }}
      readOnlyCredentials {{ {CREDENTIALS_FIELDS} }}
    }}
  }}
}}
"""

TABLES_QUERY = """
query DatabaseTables($workspace: String!, $page: Int!, $perPage: Int!) {
  workspace(slug: $workspace) {
    database {
      tables(page: $page, perPage: $perPage, withCounts: true) {
        totalPages
        items { name count }
      }
    }
  }
}
"""

TABLE_QUERY = """
query DatabaseTable($workspace: String!, $name: String!) {
  workspace(slug: $workspace) {
    database {
      table(name: $name) { name count columns { name type } }
    }
  }
}
"""

EXECUTE_QUERY = """
query ExecuteSQL($workspace: String!, $sql: String!, $maxRows: Int!) {
  workspace(slug: $workspace) {
    database {
      executeSQL(query: $sql, maxRows: $maxRows) {
        success
        errors
        errorMessage
        columns
        rows
        truncated
        durationMs
      }
    }
  }
}
"""

SAVED_QUERY_SUMMARY_FIELDS = """
  slug
  name
  description
  visibility
  updatedAt
  createdBy { displayName }
"""

SAVED_QUERY_FIELDS = f"""
  {SAVED_QUERY_SUMMARY_FIELDS}
  content
"""

SAVED_QUERIES_LIST_QUERY = f"""
query SavedQueries($workspace: String!, $search: String, $page: Int!, $perPage: Int!) {{
  workspace(slug: $workspace) {{
    savedQueries(search: $search, page: $page, perPage: $perPage) {{
      totalPages
      items {{ {SAVED_QUERY_SUMMARY_FIELDS} }}
    }}
  }}
}}
"""

SAVED_QUERY_GET_QUERY = f"""
query SavedQuery($slug: String!) {{
  savedQueryBySlug(slug: $slug) {{
    {SAVED_QUERY_FIELDS}
    workspace {{ slug }}
  }}
}}
"""

# Seconds OpenHEXA lets a SQL query run before cancelling it.
QUERY_TIMEOUT = 10
# Explanations of the error codes of a failed SQL query.
QUERY_ERRORS = {
    "QUERY_ERROR": "the query is invalid or not allowed",
    "QUERY_TIMEOUT": f"the query ran for more than {QUERY_TIMEOUT} seconds and was cancelled; "
    "filter or aggregate more, or query fewer rows",
    "MULTIPLE_STATEMENTS": "only a single SQL statement is allowed",
}


@dataclass(frozen=True)
class DatabaseCredentials:
    """Credentials to connect to the workspace database (all fields are secret)."""

    host: str
    port: int
    database: str
    username: str
    password: str = field(repr=False)
    url: str = field(repr=False)


@dataclass(frozen=True)
class TableColumn:
    """A column of a database table."""

    name: str
    type: str


@dataclass(frozen=True)
class DatabaseTable:
    """A table of the workspace database."""

    name: str
    rows: int | None
    columns: list[TableColumn] | None = None


@dataclass(frozen=True)
class QueryResult:
    """The result of a SQL query."""

    columns: list[str]
    rows: list[list[Any]]
    truncated: bool
    duration_ms: int | None


@dataclass(frozen=True)
class SavedQuerySummary:
    """A saved query in the workspace's Data Studio, without its SQL."""

    slug: str
    name: str
    description: str
    shared: bool
    author: str | None
    updated_at: datetime


@dataclass(frozen=True)
class SavedQuery(SavedQuerySummary):
    """A saved query in the workspace's Data Studio, with its SQL."""

    sql: str


class Database:
    """Reads the tables, data and credentials of the workspace database."""

    def __init__(self, transport: Transport, workspace: str) -> None:
        self._transport = transport
        self._workspace = workspace

    def tables(self, *, limit: int | None = None) -> list[DatabaseTable]:
        """List the tables of the workspace database."""

        def fetch_page(page: int, per_page: int) -> dict[str, Any]:
            variables = {"workspace": self._workspace, "page": page, "perPage": per_page}
            return self._database(TABLES_QUERY, variables)["tables"]

        return [
            DatabaseTable(name=item["name"], rows=item["count"])
            for item in self._transport.paginate(fetch_page, limit)
        ]

    def table(self, name: str) -> DatabaseTable:
        """Get a table of the workspace database, with its columns.

        Raises:
            NotFoundError: The database has no table `name`.
        """
        data = self._database(TABLE_QUERY, {"workspace": self._workspace, "name": name})["table"]
        if data is None:
            names = (table.name for table in self.tables())
            raise NotFoundError(
                f"Table '{name}' not found in the database of workspace '{self._workspace}'. "
                f"Tables: {format_options(names)}"
            )
        return DatabaseTable(
            name=data["name"],
            rows=data["count"],
            columns=[TableColumn(name=c["name"], type=c["type"]) for c in data["columns"]],
        )

    def query(self, sql: str, *, max_rows: int = 50) -> QueryResult:
        """Run a read-only SQL query on the workspace database through OpenHEXA.

        Raises:
            InvalidInputError: `max_rows` is below 1, the query failed, or column names duplicate.
            NotFoundError: The workspace does not exist or the token cannot access it.
            PermissionDeniedError: The token may not query the database.
            APIError: OpenHEXA returned an unexpected query error.
        """
        if max_rows < 1:
            raise InvalidInputError(f"Invalid max_rows {max_rows}: expected at least 1")
        variables = {"workspace": self._workspace, "sql": sql, "maxRows": max_rows}
        result = self._database(EXECUTE_QUERY, variables)["executeSQL"]
        codes: list[str] = result["errors"]
        if not result["success"]:
            explanations = "; ".join(QUERY_ERRORS.get(code, code) for code in codes)
            message = f"Could not query the database of workspace '{self._workspace}': "
            message += explanations or "no reason given"
            if result["errorMessage"]:
                message += f". PostgreSQL said: {result['errorMessage']}"
            if "PERMISSION_DENIED" in codes:
                raise PermissionDeniedError(message, codes)
            if codes and all(code in QUERY_ERRORS for code in codes):
                raise InvalidInputError(message, codes)
            raise APIError(message, codes)
        columns: list[str] = result["columns"] or []
        duplicates = [name for name, count in Counter(columns).items() if count > 1]
        if duplicates:
            # Rows arrive as objects keyed by column name, so duplicates lose values.
            raise InvalidInputError(
                f"The query returns several columns named {format_options(duplicates)}: "
                "give each column a distinct name with AS"
            )
        return QueryResult(
            columns=columns,
            rows=[[row[name] for name in columns] for row in result["rows"] or []],
            truncated=bool(result["truncated"]),
            duration_ms=result["durationMs"],
        )

    def credentials(self, *, read_only: bool = False) -> DatabaseCredentials:
        """Get credentials to connect to the workspace database.

        Raises:
            PermissionDeniedError: The token may not read database credentials.
        """
        data = self._database(CREDENTIALS_QUERY, {"workspace": self._workspace})
        credentials = data["readOnlyCredentials" if read_only else "credentials"]
        if credentials is None:
            raise PermissionDeniedError(
                f"The token may not see the database credentials of workspace "
                f"'{self._workspace}': only workspace editors and admins, and organization "
                "admins and owners, can, even for the read-only user"
            )
        return DatabaseCredentials(
            host=credentials["host"],
            port=credentials["port"],
            database=credentials["dbName"],
            username=credentials["username"],
            password=credentials["password"],
            url=credentials["url"],
        )

    def _database(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        data = self._transport.query(query, variables)["workspace"]
        if data is None:
            raise workspace_not_found(self._transport, self._workspace)
        return data["database"]


class SavedQueries:
    """Reads and creates SQL queries saved in the workspace's Data Studio."""

    def __init__(self, transport: Transport, workspace: str) -> None:
        self._transport = transport
        self._workspace = workspace

    def list(
        self, search: str | None = None, *, limit: int | None = None
    ) -> builtins.list[SavedQuerySummary]:
        """List saved queries visible to the token's user, most recently updated first."""

        def fetch_page(page: int, per_page: int) -> dict[str, Any]:
            variables = {
                "workspace": self._workspace,
                "search": search,
                "page": page,
                "perPage": per_page,
            }
            data = self._transport.query(SAVED_QUERIES_LIST_QUERY, variables)["workspace"]
            if data is None:
                raise workspace_not_found(self._transport, self._workspace)
            return data["savedQueries"]

        return [
            SavedQuerySummary(**_saved_query_fields(item))
            for item in self._transport.paginate(fetch_page, limit)
        ]

    def get(self, slug: str) -> SavedQuery:
        """Get the saved query `slug`, with its SQL.

        Raises:
            NotFoundError: The workspace has no visible saved query `slug`.
        """
        data = self._transport.query(SAVED_QUERY_GET_QUERY, {"slug": slug})["savedQueryBySlug"]
        # Slugs are unique across workspaces, so the lookup is not scoped to this one.
        if data is None or data["workspace"]["slug"] != self._workspace:
            slugs = (item.slug for item in self.list())
            raise NotFoundError(
                f"Saved query '{slug}' not found in workspace '{self._workspace}'. "
                f"Saved queries: {format_options(slugs)}"
            )
        return _saved_query(data)

    def create(
        self, name: str, sql: str, *, description: str | None = None, shared: bool = False
    ) -> SavedQuery:
        """Save a SQL query in the workspace. OpenHEXA does not validate the SQL.

        Raises:
            NotFoundError: The workspace does not exist or the token cannot access it.
            PermissionDeniedError: The token may not create saved queries.
            APIError: OpenHEXA could not record the query's history; retrying is safe.
        """
        result = self._transport.mutate(
            "createSavedQuery",
            {
                "workspaceSlug": self._workspace,
                "name": name,
                "content": sql,
                "description": description,
                "visibility": "WORKSPACE" if shared else "PRIVATE",
            },
            f"savedQuery {{ {SAVED_QUERY_FIELDS} }}",
            action=f"save query '{name}' in workspace '{self._workspace}'",
            reasons={
                "PERMISSION_DENIED": "the token may not create saved queries",
                "WORKSPACE_NOT_FOUND": "the workspace does not exist or the token cannot access it",
                "VERSIONING_UNAVAILABLE": "OpenHEXA could not record the query's history; "
                "retrying is safe",
            },
        )
        return _saved_query(result["savedQuery"])


def _saved_query(data: dict[str, Any]) -> SavedQuery:
    return SavedQuery(**_saved_query_fields(data), sql=data["content"])


def _saved_query_fields(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": data["slug"],
        "name": data["name"],
        "description": data["description"] or "",
        "shared": data["visibility"] == "WORKSPACE",
        "author": data["createdBy"]["displayName"] if data["createdBy"] else None,
        "updated_at": datetime.fromisoformat(data["updatedAt"]),
    }
