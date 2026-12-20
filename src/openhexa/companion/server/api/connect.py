"""JSON endpoints completing the OAuth `/connect` consent flow."""

from typing import Any
from urllib.parse import urlsplit

import anyio.to_thread
import httpx2
from mcp.server.auth.provider import AuthorizationParams, construct_redirect_uri
from mcp.shared.auth import OAuthClientInformationFull
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from openhexa.companion import User
from openhexa.companion.server.api.common import (
    ApiError,
    SessionAuth,
    json_error,
    json_ok,
    parse_preset,
    preset_payloads,
    read_json_object,
    verify_token,
)
from openhexa.companion.server.config import Config
from openhexa.companion.server.policy import DEFAULT_PRESET, Capability, preset_capabilities
from openhexa.companion.server.store import NewWorkspace, Store

# Most workspaces the connect endpoint accepts in one authorization flow.
MAX_WORKSPACES = 20


class ConnectApi:
    """Serves `GET /api/connect` and `POST /api/connect` for the OAuth consent page."""

    def __init__(
        self,
        config: Config,
        store: Store,
        auth: SessionAuth,
        http_transport: httpx2.BaseTransport | None,
    ) -> None:
        self._config = config
        self._store = store
        self._auth = auth
        self._http_transport = http_transport

    def routes(self) -> list[Route]:
        return [
            Route("/api/connect", self.get_pending, methods=["GET"]),
            Route("/api/connect", self.submit, methods=["POST"]),
        ]

    async def get_pending(self, request: Request) -> Response:
        """Return client and preset details for a pending OAuth authorization request."""
        request_id = request.query_params.get("request", "")
        pending = await anyio.to_thread.run_sync(self._store.oauth.get_pending, request_id)
        if pending is None:
            return json_error(
                "This connection request is unknown or has expired. "
                "Go back to your AI client and connect again.",
                status=404,
            )
        client_info = await anyio.to_thread.run_sync(
            self._store.oauth.get_client, pending.client_id
        )
        if client_info is None:
            return json_error("This connection request is unknown or has expired.", status=404)
        client = OAuthClientInformationFull.model_validate_json(client_info)
        params = AuthorizationParams.model_validate_json(pending.params)
        return json_ok(
            {
                "request_id": request_id,
                "client_name": client.client_name or "An unnamed application",
                "redirect_host": urlsplit(str(params.redirect_uri)).netloc,
                "openhexa_host": urlsplit(self._config.openhexa_url).netloc,
                "openhexa_url": self._config.openhexa_url,
                "default_preset": DEFAULT_PRESET.value,
                "presets": preset_payloads(),
            }
        )

    async def submit(self, request: Request) -> Response:
        """Approve or cancel a pending OAuth authorization and return the client redirect URL."""
        try:
            self._auth.check_origin(request)
            body = await read_json_object(request)
        except ApiError as err:
            return json_error(err.message, status=err.status)

        request_id = str(body.get("request", ""))
        pending = await anyio.to_thread.run_sync(self._store.oauth.get_pending, request_id)
        if pending is None:
            return json_error(
                "This connection request is unknown or has expired. "
                "Go back to your AI client and connect again.",
                status=404,
            )
        params = AuthorizationParams.model_validate_json(pending.params)

        if body.get("action") == "cancel":
            await anyio.to_thread.run_sync(self._store.oauth.delete_pending, request_id)
            return json_ok({"redirect_url": self._redirect_url(params, error="access_denied")})

        try:
            rows = _parse_workspace_rows(body.get("workspaces"))
            user, workspaces, capabilities = await anyio.to_thread.run_sync(self._verify_rows, rows)
        except ApiError as err:
            return json_error(err.message, status=err.status)

        code = await anyio.to_thread.run_sync(
            lambda: self._store.oauth.complete_pending(
                request_id,
                user_id=user.id,
                user_email=user.email,
                workspaces=workspaces,
                capabilities=capabilities,
            )
        )
        if code is None:
            return json_error("This connection request has expired.", status=404)
        # Keep the browser signed in on `/account` so the user can adjust presets or
        # revoke sessions without re-entering a token.
        session_id = await anyio.to_thread.run_sync(
            self._store.grants.create_session, user.id, user.email
        )
        response = json_ok({"redirect_url": self._redirect_url(params, code=code)})
        self._auth.set_cookie(response, session_id)
        return response

    def _verify_rows(
        self, rows: list[tuple[str, str, frozenset[Capability]]]
    ) -> tuple[User, list[NewWorkspace], dict[str, frozenset[Capability]]]:
        user: User | None = None
        workspaces: list[NewWorkspace] = []
        capabilities: dict[str, frozenset[Capability]] = {}
        for slug, token, caps in rows:
            owner, workspace = verify_token(self._config, self._http_transport, slug, token)
            if user is not None and owner.id != user.id:
                raise ApiError(
                    f"The token for workspace '{slug}' belongs to another OpenHEXA user "
                    "than the other tokens. All tokens must be your own."
                )
            user = owner
            workspaces.append(workspace)
            capabilities[workspace.slug] = caps
        if user is None:
            raise ApiError("Enter at least one workspace slug and token.")
        return user, workspaces, capabilities

    def _redirect_url(self, params: AuthorizationParams, **result: str) -> str:
        return construct_redirect_uri(
            str(params.redirect_uri),
            **result,
            state=params.state,
            iss=self._config.public_url,
        )


def _parse_workspace_rows(raw: Any) -> list[tuple[str, str, frozenset[Capability]]]:
    if not isinstance(raw, list):
        raise ApiError("Provide a list of workspaces to connect.")
    rows: list[tuple[str, str, frozenset[Capability]]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ApiError("Each workspace entry must be an object.")
        slug = str(item.get("slug", "")).strip()
        token = str(item.get("token", "")).strip()
        if not slug and not token:
            continue
        if not slug or not token:
            raise ApiError("Enter both a workspace slug and a token for each row.")
        if slug in seen:
            raise ApiError("Each workspace can only be entered once.")
        seen.add(slug)
        preset = parse_preset(item.get("preset", DEFAULT_PRESET.value))
        rows.append((slug, token, preset_capabilities(preset)))
    if not rows:
        raise ApiError("Enter at least one workspace slug and token.")
    if len(rows) > MAX_WORKSPACES:
        raise ApiError(f"Connect at most {MAX_WORKSPACES} workspaces at once.")
    return rows
