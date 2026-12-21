"""Workspace clients, policy checks and CLI session minting for the current MCP request."""

from collections.abc import Callable, Collection

import anyio.to_thread
import httpx2
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError

from openhexa.companion import AuthenticationError, Client, OpenHexaError
from openhexa.companion._util import format_options
from openhexa.companion.server.config import Config
from openhexa.companion.server.policy import Capability, missing_capabilities
from openhexa.companion.server.store import (
    GrantWorkspace,
    IssuedCliSession,
    Store,
    WorkspaceAccess,
)


class Access:
    """Runs library operations and mints CLI sessions under the caller's grant and policy."""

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
        """List the workspaces of the caller's grant with their capability ceilings."""
        return await anyio.to_thread.run_sync(self._store.grants.grant_workspaces, grant_id())

    async def run[T](
        self,
        workspace: str,
        operation: Callable[[Client], T],
        *,
        capability: Capability = Capability.READ,
    ) -> T:
        """Call `operation` with a client for `workspace`, after checking `capability`.

        Raises:
            ToolError: The grant does not hold the workspace, its ceiling does not allow
                `capability`, or the library raised.
        """
        grant = grant_id()
        access = await self._require_workspace(grant, workspace, (capability,))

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
                    self._store.grants.set_token_rejected, grant, workspace, True
                )
            raise ToolError(
                f"{err}. The OpenHEXA token stored for workspace '{workspace}' no longer "
                f"works: replace it at {self._config.public_url}/account"
            ) from err
        except OpenHexaError as err:
            raise ToolError(str(err)) from err
        if access.token_rejected:
            await anyio.to_thread.run_sync(
                self._store.grants.set_token_rejected, grant, workspace, False
            )
        return result

    async def create_cli_session(
        self,
        workspace: str,
        capabilities: Collection[Capability],
        *,
        lifetime: int,
    ) -> IssuedCliSession:
        """Mint a short-lived CLI proxy session if `capabilities` fit the workspace ceiling."""
        grant = grant_id()
        required = frozenset(capabilities) | {Capability.READ}
        await self._require_workspace(grant, workspace, required)
        return await anyio.to_thread.run_sync(
            lambda: self._store.cli_sessions.create(
                grant_id=grant,
                workspace=workspace,
                capabilities=required,
                lifetime=lifetime,
            )
        )

    async def _require_workspace(
        self, grant: str, workspace: str, required: Collection[Capability]
    ) -> WorkspaceAccess:
        access = await anyio.to_thread.run_sync(
            self._store.grants.workspace_access, grant, workspace
        )
        if access is None:
            slugs = [ws.slug for ws in await self.workspaces()]
            raise ToolError(
                f"Workspace '{workspace}' is not connected to this MCP server. Connected "
                f"workspaces: {format_options(slugs)}"
            )
        missing = missing_capabilities(access.capabilities, required)
        if missing:
            names = ", ".join(cap.value for cap in missing)
            raise ToolError(
                f"Workspace '{workspace}' does not allow {names} for this client. "
                f"Raise its permission preset at {self._config.public_url}/account"
            )
        return access


def grant_id() -> str:
    """Return the grant of the current MCP request, which the bearer middleware authenticated."""
    token = get_access_token()
    if token is None or token.subject is None:
        raise RuntimeError("Tool called without an authenticated grant")
    return token.subject
