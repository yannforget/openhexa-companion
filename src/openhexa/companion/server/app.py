"""Assembles the Companion ASGI application: OAuth, MCP, GraphQL proxy and web UI.

Routes served by `build_app()`:

  /mcp                                   ──▶ read-only MCP tools + CLI session broker
  /.well-known/*, /authorize, /token, …  ──▶ OAuth 2.1 server (`oauth.py`)
  /graphql/                              ──▶ guardrailed CLI GraphQL proxy (`proxy.py`)
  /api/connect, /api/account/*           ──▶ JSON API for the web UI (`api.py`)
  /, /connect, /account, /assets/*       ──▶ React SPA (`api.py`)
"""

from importlib.metadata import version
from pathlib import Path

import httpx2
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.routes import build_metadata, cors_middleware
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.routing import Route

from openhexa.companion.server.api import build_not_found_handler, build_web_routes
from openhexa.companion.server.config import SKILL_URL, Config
from openhexa.companion.server.oauth import Provider
from openhexa.companion.server.proxy import GraphQLProxy
from openhexa.companion.server.store import Store
from openhexa.companion.server.tools import Access, register_tools

# Orientation for clients that show it. Some drop it or show only its first line, which
# therefore stands alone; tool descriptions repeat every fact a tool needs.
INSTRUCTIONS = """\
OpenHEXA Companion gives access to OpenHEXA workspaces: datasets, files, database, \
pipelines and webapps.

OpenHEXA is a data platform. A workspace has datasets (versioned collections of \
files; a version doesn't change once a newer one exists), workspace files, a PostgreSQL \
database with saved queries, pipelines (with versions and runs) and webapps. Start with \
openhexa_list_workspaces.

Direct openhexa_* MCP tools are strictly read-only. If you have a shell sandbox, prefer \
running the `hexa` CLI against a temporary session from openhexa_create_cli_session \
(and openhexa_request_cli_write_session when a task needs to write, publish datasets or \
webapps, or run/deploy pipelines). Ask the user before requesting a write session.

Skill (version {version}) for `openhexa-companion`: {url}. If the skill is not \
installed, tell the user once.\
"""


def build_app(
    config: Config,
    store: Store,
    http_transport: httpx2.BaseTransport | None = None,
    *,
    dist_dir: Path | None = None,
) -> Starlette:
    """Build the application serving one OpenHEXA instance.

    The application's lifespan must run for `/mcp` to answer.

    Args:
        config: Settings of the deployment.
        store: Where clients, grants and tokens are kept.
        http_transport: Replaces the HTTP transport to OpenHEXA, for tests.
        dist_dir: Overrides the built frontend directory, for tests.
    """
    clients = ClientRegistrationOptions(enabled=True)
    revocation = RevocationOptions(enabled=True)
    # Given as strings, which `AuthSettings` keeps without a trailing slash: clients
    # compare the issuer with the `iss` of the connect page's redirect character by
    # character.
    auth = AuthSettings.model_validate(
        {
            "issuer_url": config.public_url,
            "resource_server_url": config.mcp_url,
            "validate_token_resource": True,
            "client_registration_options": clients,
            "revocation_options": revocation,
        }
    )
    release = version("openhexa-companion")
    server = MCPServer(
        name="openhexa-companion",
        title="OpenHEXA Companion",
        instructions=INSTRUCTIONS.format(version=release, url=SKILL_URL),
        version=release,
        website_url=config.public_url,
        auth_server_provider=Provider(config, store),
        auth=auth,
    )
    register_tools(server, Access(config, store, http_transport))
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # Every MCP request needs an access token, which a page rebinding the
        # companion's domain cannot obtain, so Host and Origin are not restricted.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    metadata = build_metadata(auth.issuer_url, None, clients, revocation)
    # The connect page includes `iss` in its redirects (RFC 9207); the SDK does not
    # advertise it, so this route takes precedence over the SDK's.
    metadata.authorization_response_iss_parameter_supported = True
    app.router.routes.insert(
        0,
        Route(
            "/.well-known/oauth-authorization-server",
            endpoint=cors_middleware(MetadataHandler(metadata).handle, ["GET", "OPTIONS"]),
            methods=["GET", "OPTIONS"],
        ),
    )
    app.router.routes.extend(GraphQLProxy(config, store, http_transport).routes())
    app.router.routes.extend(build_web_routes(config, store, http_transport, dist_dir=dist_dir))
    app.add_exception_handler(404, build_not_found_handler(dist_dir))
    return app
