"""JSON endpoints for managing workspaces, client permission presets and active CLI sessions."""

from datetime import UTC, datetime
from importlib.metadata import version
from typing import Any
from urllib.parse import urlsplit

import anyio.to_thread
import httpx2
from mcp.shared.auth import OAuthClientInformationFull
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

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
from openhexa.companion.server.config import SKILL_URL, Config
from openhexa.companion.server.policy import (
    DEFAULT_PRESET,
    Capability,
    preset_capabilities,
    preset_for,
)
from openhexa.companion.server.store import (
    ActiveCliSession,
    Session,
    Store,
    StoredWorkspace,
    UserGrant,
)


class AccountApi:
    """Serves `/api/account/*` for the React account dashboard."""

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
            Route("/api/account", self.get_account, methods=["GET"]),
            Route("/api/account/workspaces", self.add_workspace, methods=["POST"]),
            Route("/api/account/workspaces/{slug:str}", self.forget_workspace, methods=["DELETE"]),
            Route(
                "/api/account/grants/{grant_id:str}/workspaces",
                self.update_grant_workspaces,
                methods=["PUT"],
            ),
            Route("/api/account/grants/{grant_id:str}", self.disconnect_grant, methods=["DELETE"]),
            Route(
                "/api/account/cli-sessions/{session_id:str}",
                self.revoke_cli_session,
                methods=["DELETE"],
            ),
            Route("/api/account/cli-sessions", self.revoke_all_cli_sessions, methods=["DELETE"]),
            Route("/api/account/logout", self.logout, methods=["POST"]),
        ]

    async def get_account(self, request: Request) -> Response:
        """Return deployment info, presets and (when signed in) workspaces, grants and sessions."""
        _session_id, session = await self._auth.current_session(request)
        return json_ok(await self._account_payload(session))

    async def add_workspace(self, request: Request) -> Response:
        """Verify a workspace token, store it and sign the browser in as its OpenHEXA user."""
        try:
            self._auth.check_origin(request)
            body = await read_json_object(request)
            slug = str(body.get("slug", "")).strip()
            token = str(body.get("token", "")).strip()
            user, workspace = await anyio.to_thread.run_sync(
                verify_token, self._config, self._http_transport, slug, token
            )
        except ApiError as err:
            return json_error(err.message, status=err.status)

        await anyio.to_thread.run_sync(self._store.grants.save_workspace, user.id, workspace)
        session_id, session = await self._auth.current_session(request)
        active_session = Session(user.id, user.email)
        new_session_id: str | None = None
        if session is None or session.user_id != user.id:
            if session_id is not None:
                await anyio.to_thread.run_sync(self._store.grants.delete_session, session_id)
            new_session_id = await anyio.to_thread.run_sync(
                self._store.grants.create_session, user.id, user.email
            )

        response = json_ok(await self._account_payload(active_session))
        if new_session_id is not None:
            self._auth.set_cookie(response, new_session_id)
        return response

    async def forget_workspace(self, request: Request) -> Response:
        """Delete a user's stored workspace token and revoke active CLI sessions for it."""
        session = await self._require_session(request)
        if isinstance(session, Response):
            return session
        slug = request.path_params["slug"]
        await anyio.to_thread.run_sync(self._store.grants.forget_workspace, session.user_id, slug)
        return json_ok(await self._account_payload(session))

    async def update_grant_workspaces(self, request: Request) -> Response:
        """Update per-workspace permission presets for one connected AI client."""
        session = await self._require_session(request)
        if isinstance(session, Response):
            return session
        grant_id = request.path_params["grant_id"]
        try:
            body = await read_json_object(request)
            slugs, access = _parse_workspace_presets(grant_id, body.get("workspaces"))
        except ApiError as err:
            return json_error(err.message, status=err.status)

        await anyio.to_thread.run_sync(
            self._store.grants.set_grant_workspaces, session.user_id, [grant_id], slugs, access
        )
        return json_ok(await self._account_payload(session))

    async def disconnect_grant(self, request: Request) -> Response:
        """Revoke an AI client's grant and all its OAuth and CLI session tokens."""
        session = await self._require_session(request)
        if isinstance(session, Response):
            return session
        grant_id = request.path_params["grant_id"]
        await anyio.to_thread.run_sync(
            self._store.grants.revoke_user_grant, session.user_id, grant_id
        )
        return json_ok(await self._account_payload(session))

    async def revoke_cli_session(self, request: Request) -> Response:
        """Revoke one active CLI session immediately."""
        session = await self._require_session(request)
        if isinstance(session, Response):
            return session
        session_id = request.path_params["session_id"]
        await anyio.to_thread.run_sync(
            self._store.cli_sessions.revoke_for_user, session.user_id, session_id
        )
        return json_ok(await self._account_payload(session))

    async def revoke_all_cli_sessions(self, request: Request) -> Response:
        """Revoke every active CLI session belonging to the signed-in user."""
        session = await self._require_session(request)
        if isinstance(session, Response):
            return session
        await anyio.to_thread.run_sync(
            self._store.cli_sessions.revoke_all_for_user, session.user_id
        )
        return json_ok(await self._account_payload(session))

    async def logout(self, request: Request) -> Response:
        """End the browser session and clear its cookie."""
        try:
            self._auth.check_origin(request)
        except ApiError as err:
            return json_error(err.message, status=err.status)
        session_id, _session = await self._auth.current_session(request)
        if session_id is not None:
            await anyio.to_thread.run_sync(self._store.grants.delete_session, session_id)
        response = json_ok(await self._account_payload(None))
        self._auth.clear_cookie(response)
        return response

    async def _require_session(self, request: Request) -> Session | Response:
        try:
            self._auth.check_origin(request)
        except ApiError as err:
            return json_error(err.message, status=err.status)
        _session_id, session = await self._auth.current_session(request)
        if session is None:
            return json_error("Sign in with a workspace token to manage your account.", status=401)
        return session

    async def _account_payload(self, session: Session | None) -> dict[str, Any]:
        workspaces: list[StoredWorkspace] = []
        grants: list[UserGrant] = []
        cli_sessions: list[ActiveCliSession] = []
        if session is not None:
            workspaces, grants, cli_sessions = await anyio.to_thread.run_sync(
                self._user_state, session.user_id
            )
        return {
            "config": {
                "openhexa_host": urlsplit(self._config.openhexa_url).netloc,
                "openhexa_url": self._config.openhexa_url,
                "mcp_url": self._config.mcp_url,
                "skill_url": SKILL_URL,
                "version": version("openhexa-companion"),
            },
            "default_preset": DEFAULT_PRESET.value,
            "presets": preset_payloads(),
            "session": {"user_email": session.user_email} if session is not None else None,
            "workspaces": [
                {
                    "slug": ws.slug,
                    "name": ws.name,
                    "token_rejected": ws.token_rejected,
                }
                for ws in workspaces
            ],
            "grants": [_grant_view(grant) for grant in grants],
            "cli_sessions": [_cli_session_view(item) for item in cli_sessions],
        }

    def _user_state(
        self, user_id: str
    ) -> tuple[list[StoredWorkspace], list[UserGrant], list[ActiveCliSession]]:
        return (
            self._store.grants.user_workspaces(user_id),
            self._store.grants.user_grants(user_id),
            self._store.cli_sessions.list_for_user(user_id),
        )


def _parse_workspace_presets(
    grant_id: str, raw_map: Any
) -> tuple[list[str], dict[tuple[str, str], frozenset[Capability]]]:
    if not isinstance(raw_map, dict):
        raise ApiError("Expected `workspaces` object mapping slugs to presets or null")
    access: dict[tuple[str, str], frozenset[Capability]] = {}
    slugs: list[str] = []
    for slug, preset_value in raw_map.items():
        if not isinstance(slug, str) or not slug:
            raise ApiError("Workspace slug must be a non-empty string")
        slugs.append(slug)
        if preset_value is not None:
            preset = parse_preset(preset_value)
            access[(grant_id, slug)] = preset_capabilities(preset)
    return slugs, access


def _grant_view(grant: UserGrant) -> dict[str, Any]:
    client = OAuthClientInformationFull.model_validate_json(grant.client_info)
    hosts = sorted({urlsplit(str(uri)).netloc for uri in client.redirect_uris or []})
    return {
        "id": grant.grant_id,
        "name": client.client_name or "An unnamed application",
        "hosts": ", ".join(hosts),
        "created_at": _iso(grant.created_at),
        "last_used_at": _iso(grant.last_used_at),
        "workspaces": {
            slug: (preset.value if (preset := preset_for(caps)) is not None else None)
            for slug, caps in sorted(grant.workspaces.items())
        },
    }


def _cli_session_view(item: ActiveCliSession) -> dict[str, Any]:
    client = OAuthClientInformationFull.model_validate_json(item.client_info)
    return {
        "id": item.session_id,
        "grant_id": item.grant_id,
        "client_name": client.client_name or "An unnamed application",
        "workspace": item.workspace,
        "capabilities": sorted(cap.value for cap in item.capabilities),
        "created_at": _iso(item.created_at),
        "expires_at": _iso(item.expires_at),
    }


def _iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()
