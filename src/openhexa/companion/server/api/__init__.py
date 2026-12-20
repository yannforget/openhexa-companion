"""HTTP JSON API and React SPA routes for the companion server."""

import httpx2
from starlette.routing import Mount, Route

from openhexa.companion.server.api.account import AccountApi
from openhexa.companion.server.api.common import SessionAuth
from openhexa.companion.server.api.connect import ConnectApi
from openhexa.companion.server.api.spa import SpaRoutes
from openhexa.companion.server.config import Config
from openhexa.companion.server.store import Store


def build_web_routes(
    config: Config, store: Store, http_transport: httpx2.BaseTransport | None
) -> list[Route | Mount]:
    """Assemble the JSON API routes and SPA shell routes."""
    auth = SessionAuth(config, store)
    routes: list[Route | Mount] = []
    routes.extend(ConnectApi(config, store, auth, http_transport).routes())
    routes.extend(AccountApi(config, store, auth, http_transport).routes())
    routes.extend(SpaRoutes(config).routes())
    return routes


__all__ = ["build_web_routes"]
