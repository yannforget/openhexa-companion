"""MCP tools that mint short-lived, capability-scoped CLI proxy sessions for `hexa`."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from openhexa.companion.server.policy import Capability
from openhexa.companion.server.store import CLI_SESSION_LIFETIME, IssuedCliSession
from openhexa.companion.server.tools._access import Access
from openhexa.companion.server.tools._shared import DESTRUCTIVE, READ_ONLY, WorkspaceArg

WriteCapabilityName = Literal[
    "docs_write",
    "data_publish",
    "webapp_publish",
    "pipeline_run",
    "pipeline_deploy",
    "delete",
    "public_publish",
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
    capabilities: list[str] = Field(description="Capabilities enabled for this session.")
    expires_at: str = Field(description="ISO-8601 UTC timestamp when this session expires.")
    session_id: str = Field(description="Session identifier shown on the account page.")


def register(server: MCPServer, access: Access) -> None:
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
        issued = await access.create_cli_session(
            workspace,
            (Capability.READ,),
            lifetime=CLI_SESSION_LIFETIME,
        )
        return _result(access.public_url, issued)


def register_writes(server: MCPServer, access: Access) -> None:
    @server.tool(
        name="openhexa_request_cli_write_session",
        title="Request a write-enabled OpenHEXA CLI session",
        annotations=DESTRUCTIVE,
    )
    async def request_cli_write_session(
        workspace: WorkspaceArg,
        capabilities: Annotated[
            list[WriteCapabilityName],
            Field(
                min_length=1,
                description="Write capabilities needed for this task, such as ['data_publish'] "
                "or ['webapp_publish']. Always includes 'read'.",
            ),
        ],
        reason: Annotated[
            str,
            Field(
                min_length=1,
                max_length=300,
                description="Short description of the changes to be made, shown to the user.",
            ),
        ],
    ) -> CliSessionResult:
        """Mint a short-lived write-enabled session for `hexa` after user approval.

        Every requested capability must be allowed by the workspace's permission preset
        on the account page. The token is valid for 2 hours, pinned to `workspace`, and
        can be revoked immediately on the account page.
        """
        del reason  # Surfaced to the user in the client's approval prompt.
        requested = [Capability(name) for name in capabilities]
        issued = await access.create_cli_session(
            workspace,
            requested,
            lifetime=CLI_SESSION_LIFETIME,
        )
        return _result(access.public_url, issued)


def _result(public_url: str, issued: IssuedCliSession) -> CliSessionResult:
    return CliSessionResult(
        openhexa_url=public_url,
        workspace=issued.workspace,
        token=issued.token,
        capabilities=sorted(cap.value for cap in issued.capabilities),
        expires_at=datetime.fromtimestamp(issued.expires_at, UTC).isoformat(),
        session_id=issued.session_id,
    )
