"""Client entry point, user identity, workspace metadata and connections."""

import builtins
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx2
from pydantic import AliasPath, Field, field_validator

from openhexa.companion.auth import resolve_credentials
from openhexa.companion.database import Database, SavedQueries
from openhexa.companion.datasets import Datasets
from openhexa.companion.files import Files
from openhexa.companion.pipelines import Pipelines
from openhexa.companion.runs import Runs
from openhexa.companion.search import SearchResult, search_workspace
from openhexa.companion.transport import (
    ApiModel,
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


class User(ApiModel):
    """An OpenHEXA user."""

    id: str
    email: str


class Workspace(ApiModel):
    """An OpenHEXA workspace."""

    slug: str
    name: str
    description: str = ""
    configuration: dict[str, Any] = Field(default_factory=dict)
    docker_image: str | None = None
    public_files_url: str | None = Field(
        default=None, validation_alias=AliasPath("publicFiles", "url")
    )

    @field_validator("docker_image", mode="before")
    @classmethod
    def _empty_to_none(cls, value: str | None) -> str | None:
        return value or None


class ConnectionField(ApiModel):
    """A field of a connection.

    Secret values are hidden from `repr`.
    """

    code: str
    secret: bool
    value: str | None = Field(repr=False)


class Connection(ApiModel):
    """Credentials for an external system configured in the workspace."""

    slug: str
    name: str
    type: str
    description: str = ""
    fields: list[ConnectionField] = Field(default_factory=list)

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
        return [Connection.model_validate(item) for item in data["connections"]]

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
        return Connection.model_validate(data)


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
        refresh_token: Callable[[], str] | None = None,
    ) -> None:
        """Create a client.

        No request is sent until an operation needs one.
        """
        self._transport = Transport(
            url,
            token,
            timeout=timeout,
            http_transport=http_transport,
            refresh_token=refresh_token,
        )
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

    @classmethod
    def from_env(
        cls,
        workspace: str | None = None,
        *,
        url: str | None = None,
        env_file: Path | str | None = Path(".env"),
        env: Mapping[str, str] | None = None,
        level: str | None = None,
        timeout: float = 60,
        http_transport: httpx2.BaseTransport | None = None,
    ) -> Self:
        """Create a client from environment variables, `.env`, or a local `hexa auth login`.

        When `OPENHEXA_TOKEN` is set in the environment or `env_file`, uses it directly
        (supporting MCP sandboxes, CI/CD and direct OpenHEXA tokens). Otherwise uses the
        local Companion login from `hexa auth login` and transparently refreshes expired
        short-lived proxy sessions.
        """
        creds = resolve_credentials(
            workspace=workspace,
            url=url,
            env_file=env_file,
            env=env,
            level=level,
            timeout=timeout,
            http_transport=http_transport,
        )
        return cls(
            creds.url,
            creds.workspace,
            creds.token,
            timeout=timeout,
            http_transport=http_transport,
            refresh_token=creds.refresh_token,
        )

    def get_workspace(self) -> Workspace:
        """Read the workspace.

        Raises:
            NotFoundError: The workspace does not exist or the token cannot access it.
        """
        data = self._transport.query(WORKSPACE_QUERY, {"workspace": self.workspace})["workspace"]
        if data is None:
            raise workspace_not_found(self._transport, self.workspace)
        return Workspace.model_validate(data)

    def get_user(self) -> User:
        """Read the OpenHEXA user the token belongs to.

        Raises:
            AuthenticationError: OpenHEXA did not identify a user from the token.
        """
        data = self._transport.query(ME_QUERY)["me"]["user"]
        if data is None:
            raise AuthenticationError(f"OpenHEXA at {self._transport.host} did not identify a user")
        return User.model_validate(data)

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
        return Workspace.model_validate(result["workspace"])

    def search(
        self,
        query: str = "",
        types: Iterable[str] | None = None,
        limit: int = 20,
    ) -> SearchResult:
        """Search datasets, pipelines, webapps, saved queries and tables of the workspace."""
        return search_workspace(self._transport, self.workspace, query, types, limit)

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
