"""Client entry point, user identity, workspace metadata and connections."""

import builtins
from collections.abc import Iterable
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Self

import httpx2

from openhexa.companion.database import Database, SavedQueries
from openhexa.companion.datasets import Datasets
from openhexa.companion.files import Files
from openhexa.companion.pipelines import Pipelines
from openhexa.companion.runs import Runs
from openhexa.companion.search import Catalog, fetch_catalog
from openhexa.companion.transport import (
    AuthenticationError,
    InvalidInputError,
    NotFoundError,
    Transport,
    format_options,
    workspace_not_found,
)
from openhexa.companion.webapps import Webapps

ME_QUERY = """
query Me {
  me { user { id email } }
}
"""

WORKSPACE_FIELDS = """
  slug
  name
  description
  configuration
  dockerImage
  publicFiles { url }
"""

WORKSPACE_QUERY = f"""
query Workspace($workspace: String!) {{
  workspace(slug: $workspace) {{ {WORKSPACE_FIELDS} }}
}}
"""

CONNECTION_FIELDS = """
  slug
  name
  type
  description
  fields { code secret value }
"""

CONNECTIONS_QUERY = f"""
query Connections($workspace: String!) {{
  workspace(slug: $workspace) {{
    connections {{ {CONNECTION_FIELDS} }}
  }}
}}
"""

CONNECTION_QUERY = f"""
query Connection($workspace: String!, $slug: String!) {{
  connectionBySlug(workspaceSlug: $workspace, connectionSlug: $slug) {{ {CONNECTION_FIELDS} }}
}}
"""


@dataclass(frozen=True)
class User:
    """An OpenHEXA user."""

    id: str
    email: str


@dataclass(frozen=True)
class Workspace:
    """An OpenHEXA workspace."""

    slug: str
    name: str
    description: str
    configuration: dict[str, Any]
    docker_image: str | None
    public_files_url: str | None


@dataclass(frozen=True)
class ConnectionField:
    """A field of a connection. Secret values are hidden from `repr`."""

    code: str
    secret: bool
    value: str | None = field(repr=False)


@dataclass(frozen=True)
class Connection:
    """Credentials for an external system configured in the workspace."""

    slug: str
    name: str
    type: str
    description: str
    fields: list[ConnectionField]

    def values(self, *, include_secrets: bool = False) -> dict[str, str | None]:
        """Return field values by code, including secrets only when requested."""
        return {
            item.code: item.value if include_secrets or not item.secret else None
            for item in self.fields
        }


class Connections:
    """Reads the connections of a workspace (including secrets when the token allows)."""

    def __init__(self, transport: Transport, workspace: str) -> None:
        self._transport = transport
        self._workspace = workspace

    def list(self) -> builtins.list[Connection]:
        """List the connections of the workspace."""
        data = self._transport.query(CONNECTIONS_QUERY, {"workspace": self._workspace})["workspace"]
        if data is None:
            raise workspace_not_found(self._transport, self._workspace)
        return [_connection(item) for item in data["connections"]]

    def get(self, slug: str) -> Connection:
        """Get the connection `slug`.

        Raises:
            NotFoundError: The workspace has no connection `slug`.
        """
        data = self._transport.query(
            CONNECTION_QUERY, {"workspace": self._workspace, "slug": slug}
        )["connectionBySlug"]
        if data is None:
            slugs = (item.slug for item in self.list())
            raise NotFoundError(
                f"Connection '{slug}' not found in workspace '{self._workspace}'. "
                f"Connections: {format_options(slugs)}"
            )
        return _connection(data)


class Client:
    """Works with one OpenHEXA workspace, using a token that gives access to it.

    Close the client when done, or use it as a context manager.
    """

    def __init__(
        self,
        url: str,
        workspace: str,
        token: str,
        *,
        timeout: float = 60,
        http_transport: httpx2.BaseTransport | None = None,
    ) -> None:
        """Create a client. No request is sent until an operation needs one."""
        self._transport = Transport(url, token, timeout=timeout, http_transport=http_transport)
        self.url = self._transport.url
        self.workspace = workspace
        self.datasets = Datasets(self._transport, workspace)
        self.files = Files(self._transport, workspace)
        self.connections = Connections(self._transport, workspace)
        self.database = Database(self._transport, workspace)
        self.saved_queries = SavedQueries(self._transport, workspace)
        self.pipelines = Pipelines(self._transport, workspace)
        self.runs = Runs(self._transport, workspace, self.pipelines)
        self.webapps = Webapps(self._transport, workspace)

    def get_workspace(self) -> Workspace:
        """Read the workspace.

        Raises:
            NotFoundError: The workspace does not exist or the token cannot access it.
        """
        data = self._transport.query(WORKSPACE_QUERY, {"workspace": self.workspace})["workspace"]
        if data is None:
            raise workspace_not_found(self._transport, self.workspace)
        return _workspace(data)

    def get_user(self) -> User:
        """Read the OpenHEXA user the token belongs to.

        Raises:
            AuthenticationError: OpenHEXA did not identify a user from the token.
        """
        data = self._transport.query(ME_QUERY)["me"]["user"]
        if data is None:
            raise AuthenticationError(f"OpenHEXA at {self._transport.host} did not identify a user")
        return User(id=data["id"], email=data["email"])

    def update_homepage(self, content: str) -> Workspace:
        """Replace the workspace homepage, its description in Markdown.

        Raises:
            InvalidInputError: `content` is empty, which OpenHEXA would ignore.
            NotFoundError: The workspace does not exist or the token cannot access it.
            PermissionDeniedError: The token may not update the workspace.
        """
        if not content.strip():
            raise InvalidInputError("The workspace homepage cannot be empty")
        result = self._transport.mutate(
            "updateWorkspace",
            {"slug": self.workspace, "description": content},
            f"workspace {{ {WORKSPACE_FIELDS} }}",
            action=f"update the homepage of workspace '{self.workspace}'",
            reasons={
                "NOT_FOUND": "the workspace does not exist or the token cannot access it",
                "PERMISSION_DENIED": "only workspace editors and admins may update the homepage",
            },
        )
        return _workspace(result["workspace"])

    def catalog(self, types: Iterable[str] | None = None) -> Catalog:
        """List the datasets, pipelines, webapps, saved queries and tables of the workspace."""
        return fetch_catalog(self._transport, self.workspace, types)

    def close(self) -> None:
        """Close the HTTP connections."""
        self._transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def _workspace(data: dict[str, Any]) -> Workspace:
    return Workspace(
        slug=data["slug"],
        name=data["name"],
        description=data["description"] or "",
        configuration=data["configuration"] or {},
        docker_image=data["dockerImage"] or None,
        public_files_url=(data.get("publicFiles") or {}).get("url"),
    )


def _connection(data: dict[str, Any]) -> Connection:
    return Connection(
        slug=data["slug"],
        name=data["name"],
        type=data["type"],
        description=data["description"] or "",
        fields=[
            ConnectionField(code=item["code"], secret=item["secret"], value=item["value"])
            for item in data["fields"]
        ],
    )
