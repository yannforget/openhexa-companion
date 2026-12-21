"""MCP tool registration, workspace access wrapper, shared annotations and CLI session tools."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal

import anyio.to_thread
import httpx2
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel, Field

from openhexa.companion import AuthenticationError, Client, OpenHexaError
from openhexa.companion.server.config import Config, Level
from openhexa.companion.server.store import (
    CLI_SESSION_LIFETIME,
    GrantWorkspace,
    IssuedCliSession,
    Store,
    WorkspaceAccess,
)
from openhexa.companion.transport import format_options

# Annotations of tools that only read from OpenHEXA.
READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)
# Annotations of tools that grant write access (triggers client approval prompt).
DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)

# Items a list tool returns when no limit is given.
DEFAULT_LIST_LIMIT = 100

ListLimitArg = Annotated[int, Field(ge=1, description="Maximum number of items to return.")]

WorkspaceArg = Annotated[
    str,
    Field(description="Slug of the OpenHEXA workspace, as listed by openhexa_list_workspaces."),
]

DatasetArg = Annotated[
    str,
    Field(
        description="The dataset, as given by openhexa_list_datasets or openhexa_search: "
        "its slug, or 'workspace/slug' for a dataset shared from another workspace."
    ),
]

VersionArg = Annotated[
    str | None,
    Field(description="Name or ID of the dataset version. Defaults to the latest version."),
]

PipelineArg = Annotated[
    str,
    Field(
        description="Code of the pipeline, as given by openhexa_list_pipelines or openhexa_search."
    ),
]

RunArg = Annotated[
    str,
    Field(description="ID of the pipeline run, as listed by openhexa_list_pipeline_runs."),
]


class CliSessionResult(BaseModel):
    """Credentials for running `hexa` against the companion's guardrailed GraphQL proxy."""

    openhexa_url: str = Field(
        description=(
            "Set as OPENHEXA_URL. Points at the companion proxy, never directly at OpenHEXA."
        )
    )
    workspace: str = Field(description="Set as OPENHEXA_WORKSPACE.")
    token: str = Field(
        description="Set as OPENHEXA_TOKEN. Short-lived session token; never commit or embed it."
    )
    level: str = Field(description="Permission level enabled for this session.")
    expires_at: str = Field(description="ISO-8601 UTC timestamp when this session expires.")
    session_id: str = Field(description="Session identifier shown on the account page.")


class Access:
    """Runs read-only library operations and mints CLI sessions under the caller's grant."""

    def __init__(
        self, config: Config, store: Store, http_transport: httpx2.BaseTransport | None
    ) -> None:
        self._config = config
        self._store = store
        self._http_transport = http_transport

    @property
    def public_url(self) -> str:
        """Public base URL of this companion deployment (also the GraphQL proxy base URL)."""
        return self._config.public_url

    async def workspaces(self) -> list[GrantWorkspace]:
        """List the workspaces of the caller's grant with their permission levels."""
        return await anyio.to_thread.run_sync(self._store.grant_workspaces, _grant_id())

    async def run[T](self, workspace: str, operation: Callable[[Client], T]) -> T:
        """Call a read-only `operation` with a client for `workspace`.

        Raises:
            ToolError: The grant does not hold `workspace`, or the library raised.
        """
        grant = _grant_id()
        access = await self._require_workspace(grant, workspace, Level.READ_ONLY)

        def call() -> T:
            with Client(
                self._config.openhexa_url,
                workspace,
                access.token,
                http_transport=self._http_transport,
            ) as client:
                return operation(client)

        try:
            result = await anyio.to_thread.run_sync(call)
        except AuthenticationError as err:
            if not access.token_rejected:
                await anyio.to_thread.run_sync(
                    self._store.set_token_rejected, grant, workspace, True
                )
            raise ToolError(
                f"{err}. The OpenHEXA token stored for workspace '{workspace}' no longer "
                f"works: replace it at {self._config.public_url}/account"
            ) from err
        except OpenHexaError as err:
            raise ToolError(str(err)) from err
        if access.token_rejected:
            await anyio.to_thread.run_sync(self._store.set_token_rejected, grant, workspace, False)
        return result

    async def create_cli_session(
        self, workspace: str, level: Level, *, lifetime: int = CLI_SESSION_LIFETIME
    ) -> IssuedCliSession:
        """Mint a short-lived CLI proxy session if `level` fits the workspace ceiling."""
        grant = _grant_id()
        await self._require_workspace(grant, workspace, level)
        return await anyio.to_thread.run_sync(
            lambda: self._store.create_cli_session(
                grant_id=grant, workspace=workspace, level=level, lifetime=lifetime
            )
        )

    async def _require_workspace(
        self, grant: str, workspace: str, required: Level
    ) -> WorkspaceAccess:
        access = await anyio.to_thread.run_sync(self._store.workspace_access, grant, workspace)
        if access is None:
            slugs = [ws.slug for ws in await self.workspaces()]
            raise ToolError(
                f"Workspace '{workspace}' is not connected to this MCP server. Connected "
                f"workspaces: {format_options(slugs)}"
            )
        if access.level < required:
            raise ToolError(
                f"Workspace '{workspace}' is set to '{access.level.value}' for this client and "
                f"does not allow '{required.value}' sessions. Raise its permission preset at "
                f"{self._config.public_url}/account"
            )
        return access


def register_tools(server: MCPServer, access: Access) -> None:
    """Register all read-only MCP tools and the two CLI session broker tools on `server`."""
    from openhexa.companion.server.tools import data, pipelines, workspace

    workspace.register(server, access)
    _register_cli_sessions(server, access)
    data.register(server, access)
    pipelines.register(server, access)


def is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def truncation_note(total: int, limit: int, what: str, argument: str = "limit") -> str | None:
    """Explain that only `limit` of `total` items are shown, and which argument raises it."""
    if total <= limit:
        return None
    return f"Showing {limit} of {total} {what}. Call again with a higher {argument} to see more."


def join_notes(*notes: str | None) -> str | None:
    return " ".join(note for note in notes if note) or None


def _register_cli_sessions(server: MCPServer, access: Access) -> None:
    @server.tool(
        name="openhexa_create_cli_session",
        title="Start a read-only OpenHEXA CLI session",
        annotations=READ_ONLY,
    )
    async def create_cli_session(workspace: WorkspaceArg) -> CliSessionResult:
        """Mint a short-lived read-only session for running `hexa` in a shell sandbox.

        Returns OPENHEXA_URL (the companion's guardrailed GraphQL proxy, not
        app.openhexa.org), OPENHEXA_WORKSPACE and a temporary OPENHEXA_TOKEN valid for
        2 hours, pinned to `workspace` and restricted to read operations (datasets,
        workspace files, database SQL, pipelines, runs and webapps; no writes and no
        secrets). Install the CLI from package `openhexa-companion` (not `openhexa.sdk`).
        Call this tool again to renew when the token expires. Export these variables in
        the shell rather than committing them to `.env` or webapp builds.
        """
        issued = await access.create_cli_session(workspace, Level.READ_ONLY)
        return _cli_session_result(access.public_url, issued)

    @server.tool(
        name="openhexa_request_cli_write_session",
        title="Request a write-enabled OpenHEXA CLI session",
        annotations=DESTRUCTIVE,
    )
    async def request_cli_write_session(
        workspace: WorkspaceArg,
        reason: Annotated[
            str,
            Field(
                min_length=1,
                max_length=300,
                description="Short description of the changes to be made, shown to the user.",
            ),
        ],
        level: Annotated[
            Literal["builder", "full"],
            Field(
                description="Permission level needed: 'builder' for editing docs/queries, "
                "publishing datasets, uploading private files and publishing private webapps; "
                "'full' for running/deploying pipelines, deletes or publishing public items."
            ),
        ] = "builder",
    ) -> CliSessionResult:
        """Mint a short-lived write-enabled session for `hexa` after user approval.

        The requested level must not exceed the workspace's permission preset on the
        account page. Defaults to 'builder' so routine publishes stay below 'full'
        unless pipeline runs, deploys, deletes or public publishing are explicitly
        needed. The token is valid for 2 hours, pinned to `workspace`, and can be
        revoked immediately on the account page.
        """
        del reason  # Surfaced to the user in the client's approval prompt.
        issued = await access.create_cli_session(workspace, Level(level))
        return _cli_session_result(access.public_url, issued)


def _cli_session_result(public_url: str, issued: IssuedCliSession) -> CliSessionResult:
    return CliSessionResult(
        openhexa_url=public_url,
        workspace=issued.workspace,
        token=issued.token,
        level=issued.level.value,
        expires_at=datetime.fromtimestamp(issued.expires_at, UTC).isoformat(),
        session_id=issued.session_id,
    )


def _grant_id() -> str:
    token = get_access_token()
    if token is None or token.subject is None:
        raise RuntimeError("Tool called without an authenticated grant")
    return token.subject


__all__ = [
    "DEFAULT_LIST_LIMIT",
    "DESTRUCTIVE",
    "READ_ONLY",
    "Access",
    "DatasetArg",
    "ListLimitArg",
    "PipelineArg",
    "RunArg",
    "VersionArg",
    "WorkspaceArg",
    "is_uuid",
    "join_notes",
    "register_tools",
    "truncation_note",
]
