"""Tools listing and reading the workspaces of a grant."""

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from openhexa.companion import Workspace
from openhexa.companion.server.policy import Capability, preset_for
from openhexa.companion.server.tools._access import Access
from openhexa.companion.server.tools._shared import DESTRUCTIVE, READ_ONLY, WorkspaceArg


class WorkspaceSummary(BaseModel):
    workspace: str = Field(description="Slug identifying the workspace in other tools.")
    name: str = Field(description="Display name of the workspace.")
    token_rejected: bool = Field(description="OpenHEXA rejected the stored token on its last use.")
    preset: str | None = Field(
        description="Permission preset configured on the account page, if any."
    )
    capabilities: list[str] = Field(
        description="Capabilities allowed on this workspace for this client."
    )


class WorkspaceList(BaseModel):
    workspaces: list[WorkspaceSummary] = Field(description="Workspaces this MCP server can access.")


class WorkspaceDetails(BaseModel):
    workspace: str = Field(description="Slug of the workspace.")
    name: str = Field(description="Display name of the workspace.")
    homepage: str = Field(description="The workspace homepage in Markdown.")
    docker_image: str | None = Field(description="Image running pipelines and notebooks.")


def register(server: MCPServer, access: Access) -> None:
    @server.tool(
        name="openhexa_list_workspaces",
        title="List OpenHEXA workspaces",
        annotations=READ_ONLY,
    )
    async def list_workspaces() -> WorkspaceList:
        """List the OpenHEXA workspaces this MCP server can access, by slug and name.

        The user chooses these workspaces when connecting, and changes them on the
        MCP server's account page. token_rejected is true when OpenHEXA rejected the
        workspace's stored token on its last use: tools for that workspace fail until the
        user replaces the token on the account page.
        """
        return WorkspaceList(
            workspaces=[
                WorkspaceSummary(
                    workspace=ws.slug,
                    name=ws.name,
                    token_rejected=ws.token_rejected,
                    preset=preset.value if (preset := preset_for(ws.capabilities)) else None,
                    capabilities=sorted(cap.value for cap in ws.capabilities),
                )
                for ws in await access.workspaces()
            ]
        )

    @server.tool(
        name="openhexa_get_workspace",
        title="Get an OpenHEXA workspace",
        annotations=READ_ONLY,
    )
    async def get_workspace(workspace: WorkspaceArg) -> WorkspaceDetails:
        """Read an OpenHEXA workspace: its name, Docker image and homepage.

        The homepage is Markdown written by workspace members, often describing the
        workspace's purpose, data sources and conventions; it is empty if they wrote
        none. Workspace files referenced in the homepage (such as docs/index.md) are
        read with `hexa files` using openhexa_create_cli_session. docker_image is null
        when pipelines and notebooks use the default image.
        """
        return _details(await access.run(workspace, lambda client: client.get_workspace()))


def register_writes(server: MCPServer, access: Access) -> None:
    @server.tool(
        name="openhexa_update_workspace_homepage",
        title="Replace the homepage of an OpenHEXA workspace",
        annotations=DESTRUCTIVE,
    )
    async def update_workspace_homepage(
        workspace: WorkspaceArg,
        homepage: Annotated[
            str,
            Field(min_length=1, description="The complete new homepage, in Markdown."),
        ],
    ) -> WorkspaceDetails:
        """Replace the whole homepage of an OpenHEXA workspace with new Markdown.

        The previous content is overwritten, not merged, and OpenHEXA keeps no history of
        it. Only workspace editors and admins may change the homepage.
        """
        return _details(
            await access.run(
                workspace,
                lambda client: client.update_homepage(homepage),
                capability=Capability.DOCS_WRITE,
            )
        )


def _details(info: Workspace) -> WorkspaceDetails:
    return WorkspaceDetails(
        workspace=info.slug,
        name=info.name,
        homepage=info.description,
        docker_image=info.docker_image,
    )
