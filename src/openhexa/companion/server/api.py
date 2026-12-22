"""JSON API routes and static SPA serving for the `/connect`, `/account` and CLI auth flows.

Browser and local CLI flows served alongside the compiled React app:

  /api/connect       (GET/POST)  ──▶ OAuth consent: verify/reuse workspaces, complete grant,
                                     set signed session cookie, return client redirect URL
  /api/account*      (GET/POST/  ──▶ Manage saved workspace tokens, per-client permission
                      PUT/DELETE)    levels, OAuth grants and active CLI sessions (cookie auth)
  /api/cli/*         (GET/POST/  ──▶ Local CLI / Python library session minting & workspace
                      DELETE)        listing (OAuth Bearer access token auth)
  /, /connect, /account,         ──▶ React SPA
  /cli/callback, /assets/*
"""

import hashlib
import hmac
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio.to_thread
import httpx2
from mcp.server.auth.provider import AuthorizationParams, construct_redirect_uri
from mcp.shared.auth import OAuthClientInformationFull
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from openhexa.companion import (
    APIError,
    AuthenticationError,
    Client,
    NotFoundError,
    OpenHexaError,
    User,
)
from openhexa.companion.server.config import (
    DEFAULT_LEVEL,
    PRESETS,
    SKILL_DOWNLOAD_URL,
    Config,
    Level,
)
from openhexa.companion.server.store import (
    SESSION_LIFETIME,
    ActiveCliSession,
    NewWorkspace,
    Session,
    Store,
    StoredWorkspace,
    UserGrant,
)
from openhexa.companion.transport import format_options

SESSION_COOKIE = "companion_session"
logger = logging.getLogger(__name__)
MAX_WORKSPACES = 20
EXPIRED_CONNECT_REQUEST = "This connection request has expired or doesn't exist. Go back to your client and connect again."
# Headers on every JSON API response: never cache tokens or account state.
API_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
# Headers on HTML SPA responses: no framing, strict self-only CSP (no inline scripts).
SPA_HEADERS = {
    **API_HEADERS,
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
}
# Bundled frontend location inside the installed server package (built in Docker).
_PACKAGED_FRONTEND = Path(__file__).resolve().parent / "static" / "app"
# Repository checkout location when running from source after `npm run build`.
_REPO_FRONTEND = Path(__file__).resolve().parents[4] / "frontend" / "dist"


class ApiError(Exception):
    """A client-facing API error returned as JSON `{"error": message}`."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def build_not_found_handler(dist_dir: Path | None = None) -> Callable[..., Response]:
    """Handle unknown addresses: browsers get the web UI's own page, others plain text."""
    dist = _find_frontend(dist_dir)

    def not_found(request: Request, _exc: Exception) -> Response:
        wants_page = "text/html" in request.headers.get("accept", "")
        if wants_page and dist is not None and (dist / "index.html").is_file():
            return FileResponse(dist / "index.html", status_code=404, headers=SPA_HEADERS)
        return PlainTextResponse("Not Found", status_code=404)

    return not_found


def _find_frontend(dist_dir: Path | None) -> Path | None:
    return dist_dir or next(
        (d for d in (_PACKAGED_FRONTEND, _REPO_FRONTEND) if (d / "index.html").is_file()), None
    )


def build_web_routes(
    config: Config,
    store: Store,
    http_transport: httpx2.BaseTransport | None,
    *,
    dist_dir: Path | None = None,
) -> list[Route | Mount]:
    """Assemble the `/api/*` JSON endpoints and static SPA shell routes."""
    session_key = config.derive_key("session")
    allowed_origin = _origin(config.public_url)
    secure_cookie = urlsplit(config.public_url).scheme == "https"
    dist = _find_frontend(dist_dir)

    async def get_connect(request: Request) -> Response:
        request_id = request.query_params.get("request", "")
        pending = await anyio.to_thread.run_sync(store.get_pending, request_id)
        if pending is None:
            raise ApiError(EXPIRED_CONNECT_REQUEST, status=404)
        client_info = await anyio.to_thread.run_sync(store.get_client, pending.client_id)
        if client_info is None:
            raise ApiError(EXPIRED_CONNECT_REQUEST, status=404)
        client_name, _ = _client_display(client_info)
        params = AuthorizationParams.model_validate_json(pending.params)
        _session_id, session = await _current_session(request, store, session_key)
        saved: list[StoredWorkspace] = []
        if session is not None:
            saved = await anyio.to_thread.run_sync(store.user_workspaces, session.user_id)
        return _json_ok(
            {
                "request_id": request_id,
                "client_name": client_name,
                "redirect_host": urlsplit(str(params.redirect_uri)).netloc,
                "openhexa_host": urlsplit(config.openhexa_url).netloc,
                "openhexa_url": config.openhexa_url,
                "default_preset": DEFAULT_LEVEL.value,
                "presets": _preset_payloads(),
                "session": {"user_email": session.user_email} if session is not None else None,
                "saved_workspaces": [
                    {"slug": ws.slug, "name": ws.name, "token_rejected": ws.token_rejected}
                    for ws in saved
                ],
            }
        )

    async def submit_connect(request: Request) -> Response:
        _check_origin(request, allowed_origin)
        body = await _read_json_object(request)
        request_id = _str_field(body, "request")
        pending = await anyio.to_thread.run_sync(store.get_pending, request_id)
        if pending is None:
            raise ApiError(EXPIRED_CONNECT_REQUEST, status=404)
        params = AuthorizationParams.model_validate_json(pending.params)

        def redirect_url(**result: str) -> str:
            return construct_redirect_uri(
                str(params.redirect_uri), **result, state=params.state, iss=config.public_url
            )

        if body.get("action") == "cancel":
            await anyio.to_thread.run_sync(store.delete_pending, request_id)
            return _json_ok({"redirect_url": redirect_url(error="access_denied")})

        new_rows, reused_rows = _parse_connect_rows(body.get("workspaces"))
        _session_id, session = await _current_session(request, store, session_key)
        reused_slugs: list[str] = []
        levels: dict[str, Level] = {}
        if reused_rows:
            if session is None:
                raise ApiError(
                    "Your session has expired. Reload this page and enter your workspace tokens again.",
                    status=401,
                )
            saved_slugs = {
                ws.slug
                for ws in await anyio.to_thread.run_sync(store.user_workspaces, session.user_id)
            }
            for slug, level in reused_rows:
                if slug not in saved_slugs:
                    raise ApiError(
                        f"Workspace '{slug}' is no longer saved on your account. Reload this "
                        "page and try again."
                    )
                reused_slugs.append(slug)
                levels[slug] = level

        workspaces: list[NewWorkspace] = []
        if new_rows:
            owner, workspaces, new_levels = await anyio.to_thread.run_sync(
                _verify_rows, config, http_transport, new_rows
            )
            _check_token_owner(owner, session)
            user_id, user_email = owner.id, owner.email
            levels.update(new_levels)
        elif session is not None:
            user_id, user_email = session.user_id, session.user_email
        else:
            raise ApiError("Select or enter at least one workspace to connect.")

        try:
            code = await anyio.to_thread.run_sync(
                lambda: store.complete_pending(
                    request_id,
                    user_id=user_id,
                    user_email=user_email,
                    workspaces=workspaces,
                    reused_workspaces=reused_slugs,
                    levels=levels,
                )
            )
        except ValueError as err:
            raise ApiError(str(err)) from None
        if code is None:
            raise ApiError(EXPIRED_CONNECT_REQUEST, status=404)
        # Sign the browser into `/account` so the user can adjust levels or revoke sessions.
        session_id = await anyio.to_thread.run_sync(store.create_session, user_id, user_email)
        response = _json_ok({"redirect_url": redirect_url(code=code)})
        _set_session_cookie(response, session_key, session_id, secure=secure_cookie)
        return response

    async def get_account(request: Request) -> Response:
        _session_id, session = await _current_session(request, store, session_key)
        return _json_ok(await _account_payload(config, store, session))

    async def add_workspace(request: Request) -> Response:
        _check_origin(request, allowed_origin)
        body = await _read_json_object(request)
        slug = _str_field(body, "slug")
        token = _str_field(body, "token")
        user, workspace = await anyio.to_thread.run_sync(
            _verify_token, config, http_transport, slug, token
        )
        _session_id, session = await _current_session(request, store, session_key)
        _check_token_owner(user, session)
        await anyio.to_thread.run_sync(store.save_workspace, user.id, workspace)
        active = Session(user.id, user.email)
        new_session_id: str | None = None
        if session is None:
            new_session_id = await anyio.to_thread.run_sync(
                store.create_session, user.id, user.email
            )

        response = _json_ok(await _account_payload(config, store, active))
        if new_session_id is not None:
            _set_session_cookie(response, session_key, new_session_id, secure=secure_cookie)
        return response

    async def forget_workspace(request: Request) -> Response:
        session = await _require_session(request, store, session_key, allowed_origin)
        slug = request.path_params["slug"]
        await anyio.to_thread.run_sync(store.forget_workspace, session.user_id, slug)
        return _json_ok(await _account_payload(config, store, session))

    async def update_grant_workspaces(request: Request) -> Response:
        session = await _require_session(request, store, session_key, allowed_origin)
        grant_id = request.path_params["grant_id"]
        body = await _read_json_object(request)
        workspaces = _parse_workspace_levels(body.get("workspaces"))
        await anyio.to_thread.run_sync(
            store.set_grant_workspaces, session.user_id, grant_id, workspaces
        )
        return _json_ok(await _account_payload(config, store, session))

    async def disconnect_grant(request: Request) -> Response:
        session = await _require_session(request, store, session_key, allowed_origin)
        grant_id = request.path_params["grant_id"]
        await anyio.to_thread.run_sync(store.revoke_user_grant, session.user_id, grant_id)
        return _json_ok(await _account_payload(config, store, session))

    async def revoke_cli_session(request: Request) -> Response:
        session = await _require_session(request, store, session_key, allowed_origin)
        session_id = request.path_params["session_id"]
        await anyio.to_thread.run_sync(store.revoke_cli_session, session.user_id, session_id)
        return _json_ok(await _account_payload(config, store, session))

    async def revoke_all_cli_sessions(request: Request) -> Response:
        session = await _require_session(request, store, session_key, allowed_origin)
        await anyio.to_thread.run_sync(store.revoke_all_cli_sessions, session.user_id)
        return _json_ok(await _account_payload(config, store, session))

    async def logout(request: Request) -> Response:
        _check_origin(request, allowed_origin)
        session_id, _session = await _current_session(request, store, session_key)
        if session_id is not None:
            await anyio.to_thread.run_sync(store.delete_session, session_id)
        response = _json_ok(await _account_payload(config, store, None))
        response.delete_cookie(SESSION_COOKIE, secure=secure_cookie, httponly=True, samesite="lax")
        return response

    async def cli_workspaces(request: Request) -> Response:
        grant_id = await _require_oauth_grant(request, store)
        workspaces = await anyio.to_thread.run_sync(store.grant_workspaces, grant_id)
        return _json_ok(
            {
                "workspaces": [
                    {
                        "slug": ws.slug,
                        "name": ws.name,
                        "level": ws.level.value,
                        "token_rejected": ws.token_rejected,
                    }
                    for ws in workspaces
                ]
            }
        )

    async def cli_create_session(request: Request) -> Response:
        grant_id = await _require_oauth_grant(request, store)
        body = await _read_json_object(request)
        workspace = _str_field(body, "workspace")
        if not workspace:
            raise ApiError("Provide a workspace slug.")
        access = await anyio.to_thread.run_sync(store.workspace_access, grant_id, workspace)
        if access is None:
            connected = await anyio.to_thread.run_sync(store.grant_workspaces, grant_id)
            slugs = [ws.slug for ws in connected]
            raise ApiError(
                f"Workspace '{workspace}' is not connected to this login. Connected workspaces: "
                f"{format_options(slugs)}",
                status=404,
            )
        raw_level = body.get("level")
        level = access.level if raw_level is None else _parse_level(raw_level)
        if level > access.level:
            raise ApiError(
                f"Workspace '{workspace}' is set to '{access.level.value}' for this client and "
                f"does not allow '{level.value}' sessions. Raise its permission level at "
                f"{config.public_url}/account",
                status=403,
            )
        issued = await anyio.to_thread.run_sync(
            lambda: store.create_cli_session(grant_id=grant_id, workspace=workspace, level=level)
        )
        return _json_ok(
            {
                "session_id": issued.session_id,
                "token": issued.token,
                "workspace": issued.workspace,
                "level": issued.level.value,
                "expires_at": _iso(issued.expires_at),
            }
        )

    async def cli_revoke_session(request: Request) -> Response:
        grant_id = await _require_oauth_grant(request, store)
        session_id = request.path_params["session_id"]
        revoked = await anyio.to_thread.run_sync(
            store.revoke_grant_cli_session, grant_id, session_id
        )
        return _json_ok({"revoked": revoked})

    async def cli_create_secret_request(request: Request) -> Response:
        grant_id = await _require_oauth_grant(request, store)
        body = await _read_json_object(request)
        workspace = _str_field(body, "workspace")
        connection = _str_field(body, "connection")
        if not workspace or not connection:
            raise ApiError("Provide both a workspace slug and a connection slug.")
        access = await anyio.to_thread.run_sync(store.workspace_access, grant_id, workspace)
        if access is None:
            connected = await anyio.to_thread.run_sync(store.grant_workspaces, grant_id)
            raise ApiError(
                f"Workspace '{workspace}' is not connected to this login. Connected workspaces: "
                f"{format_options(ws.slug for ws in connected)}",
                status=404,
            )
        request_id = await anyio.to_thread.run_sync(
            store.create_secret_request, grant_id, workspace, connection
        )
        return _json_ok(
            {"id": request_id, "approve_url": f"{config.public_url}/approve/{request_id}"}
        )

    async def cli_poll_secret_request(request: Request) -> Response:
        grant_id = await _require_oauth_grant(request, store)
        request_id = request.path_params["request_id"]
        status, consumed = await anyio.to_thread.run_sync(
            store.poll_secret_request, request_id, grant_id
        )
        if consumed is None:
            return _json_ok({"status": status})

        def fetch() -> dict[str, Any]:
            with Client(
                config.openhexa_url,
                consumed.workspace,
                consumed.openhexa_token,
                http_transport=http_transport,
            ) as oh:
                conn = oh.connections.get(consumed.connection)
            return {
                "slug": conn.slug,
                "name": conn.name,
                "type": conn.type,
                "description": conn.description,
                "fields": conn.values(include_secrets=True),
            }

        try:
            connection_data = await anyio.to_thread.run_sync(fetch)
        except OpenHexaError as err:
            raise ApiError(str(err), status=400) from err
        logger.info(
            "secret pull consumed grant=%s workspace=%s connection=%s",
            grant_id,
            consumed.workspace,
            consumed.connection,
        )
        return _json_ok({"status": "approved", "connection": connection_data})

    async def get_approve(request: Request) -> Response:
        request_id = request.path_params["request_id"]
        _session_id, session = await _current_session(request, store, session_key)
        if session is None:
            return _json_ok({"authenticated": False, "openhexa_url": config.openhexa_url})
        info = await anyio.to_thread.run_sync(
            store.get_secret_request_for_user, request_id, session.user_id
        )
        if info is None:
            raise ApiError(
                "This approval request has expired, doesn't exist or belongs to another account.",
                status=404,
            )
        return _json_ok(
            {
                "authenticated": True,
                "user_email": session.user_email,
                "client_name": _client_display(info.client_info)[0],
                "workspace": info.workspace,
                "connection": info.connection,
                "status": info.status,
                # Relative, so that the countdown does not depend on the browser's clock.
                "expires_in": max(0, info.expires_at - int(time.time())),
            }
        )

    async def submit_approve(request: Request) -> Response:
        session = await _require_session(request, store, session_key, allowed_origin)
        request_id = request.path_params["request_id"]
        body = await _read_json_object(request)
        action = body.get("action")
        if action not in {"approve", "deny"}:
            raise ApiError("Expected `action` to be 'approve' or 'deny'.")
        approved = action == "approve"
        updated = await anyio.to_thread.run_sync(
            lambda: store.decide_secret_request(request_id, session.user_id, approved=approved)
        )
        if not updated:
            raise ApiError(
                "This approval request has expired or has already been answered.", status=404
            )
        return _json_ok({"status": "approved" if approved else "denied"})

    async def spa_home(_request: Request) -> Response:
        return RedirectResponse(f"{config.public_url}/account", headers=SPA_HEADERS)

    async def spa_index(_request: Request) -> Response:
        if dist is None or not (dist / "index.html").is_file():
            return PlainTextResponse(
                "Frontend not built. Run `npm run build` in `frontend/`.",
                status_code=503,
                headers=SPA_HEADERS,
            )
        return FileResponse(dist / "index.html", headers=SPA_HEADERS)

    async def spa_asset(request: Request) -> Response:
        name = request.url.path.lstrip("/")
        if dist is not None and (target := dist / name).is_file():
            return FileResponse(target)
        return PlainTextResponse("Not found", status_code=404)

    routes: list[Route | Mount] = [
        Route("/api/connect", _api(get_connect), methods=["GET"]),
        Route("/api/connect", _api(submit_connect), methods=["POST"]),
        Route("/api/account", _api(get_account), methods=["GET"]),
        Route("/api/account/workspaces", _api(add_workspace), methods=["POST"]),
        Route("/api/account/workspaces/{slug:str}", _api(forget_workspace), methods=["DELETE"]),
        Route(
            "/api/account/grants/{grant_id:str}/workspaces",
            _api(update_grant_workspaces),
            methods=["PUT"],
        ),
        Route("/api/account/grants/{grant_id:str}", _api(disconnect_grant), methods=["DELETE"]),
        Route(
            "/api/account/cli-sessions/{session_id:str}",
            _api(revoke_cli_session),
            methods=["DELETE"],
        ),
        Route("/api/account/cli-sessions", _api(revoke_all_cli_sessions), methods=["DELETE"]),
        Route("/api/account/logout", _api(logout), methods=["POST"]),
        Route("/api/cli/workspaces", _api(cli_workspaces), methods=["GET"]),
        Route("/api/cli/sessions", _api(cli_create_session), methods=["POST"]),
        Route("/api/cli/sessions/{session_id:str}", _api(cli_revoke_session), methods=["DELETE"]),
        Route("/api/cli/secret-requests", _api(cli_create_secret_request), methods=["POST"]),
        Route(
            "/api/cli/secret-requests/{request_id:str}",
            _api(cli_poll_secret_request),
            methods=["GET"],
        ),
        Route("/api/approve/{request_id:str}", _api(get_approve), methods=["GET"]),
        Route("/api/approve/{request_id:str}", _api(submit_approve), methods=["POST"]),
        Route("/", spa_home, methods=["GET"]),
        Route("/account", spa_index, methods=["GET"]),
        Route("/connect", spa_index, methods=["GET"]),
        Route("/cli/callback", spa_index, methods=["GET"]),
        Route("/approve/{request_id:str}", spa_index, methods=["GET"]),
        Route("/favicon.png", spa_asset, methods=["GET"]),
        Route("/logo.svg", spa_asset, methods=["GET"]),
    ]
    if dist is not None and (dist / "assets").is_dir():
        routes.append(Mount("/assets", StaticFiles(directory=dist / "assets"), name="assets"))
    return routes


def _api(
    handler: Callable[[Request], Awaitable[Response]],
) -> Callable[[Request], Awaitable[Response]]:
    """Turn `ApiError` raised by a JSON route handler into `{"error": ...}`."""

    async def wrapped(request: Request) -> Response:
        try:
            return await handler(request)
        except ApiError as err:
            return _json_error(err.message, status=err.status)

    return wrapped


def _sign(session_key: bytes, session_id: str) -> str:
    return hmac.new(session_key, session_id.encode(), hashlib.sha256).hexdigest()


def _set_session_cookie(
    response: Response, session_key: bytes, session_id: str, *, secure: bool
) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        f"{session_id}.{_sign(session_key, session_id)}",
        max_age=SESSION_LIFETIME,
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def _check_origin(request: Request, allowed_origin: str) -> None:
    origin = request.headers.get("origin")
    if origin is None or _origin(origin) != allowed_origin:
        raise ApiError("Cross-origin request rejected", status=403)


async def _current_session(
    request: Request, store: Store, session_key: bytes
) -> tuple[str | None, Session | None]:
    session_id, _, signature = request.cookies.get(SESSION_COOKIE, "").rpartition(".")
    if not session_id or not hmac.compare_digest(signature, _sign(session_key, session_id)):
        return None, None
    session = await anyio.to_thread.run_sync(store.get_session, session_id)
    return (session_id, session) if session is not None else (None, None)


async def _require_session(
    request: Request, store: Store, session_key: bytes, allowed_origin: str
) -> Session:
    _check_origin(request, allowed_origin)
    _session_id, session = await _current_session(request, store, session_key)
    if session is None:
        raise ApiError("Your session has expired. Sign in again to continue.", status=401)
    return session


def _check_token_owner(owner: User, session: Session | None) -> None:
    """Refuse a token of another user, which would silently switch the browser to their account."""
    if session is not None and owner.id != session.user_id:
        raise ApiError(
            "This token belongs to a different OpenHEXA user than the account you are signed in "
            "to. To use the other account, sign out from your account page first."
        )


async def _require_oauth_grant(request: Request, store: Store) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError("Missing OAuth access token. Run `hexa auth login`.", status=401)
    access = await anyio.to_thread.run_sync(store.get_access_token, token.strip())
    if access is None:
        raise ApiError("Invalid or expired OAuth access token. Run `hexa auth login`.", status=401)
    return access.grant_id


async def _account_payload(config: Config, store: Store, session: Session | None) -> dict[str, Any]:
    workspaces: list[StoredWorkspace] = []
    grants: list[UserGrant] = []
    cli_sessions: list[ActiveCliSession] = []
    if session is not None:
        uid = session.user_id
        workspaces, grants, cli_sessions = await anyio.to_thread.run_sync(
            lambda: (
                store.user_workspaces(uid),
                store.user_grants(uid),
                store.list_cli_sessions(uid),
            )
        )
    return {
        "config": {
            "openhexa_host": urlsplit(config.openhexa_url).netloc,
            "openhexa_url": config.openhexa_url,
            "mcp_url": config.mcp_url,
            "skill_url": SKILL_DOWNLOAD_URL,
            "version": version("openhexa-companion"),
        },
        "default_preset": DEFAULT_LEVEL.value,
        "presets": _preset_payloads(),
        "session": {"user_email": session.user_email} if session is not None else None,
        "workspaces": [
            {"slug": ws.slug, "name": ws.name, "token_rejected": ws.token_rejected}
            for ws in workspaces
        ],
        "grants": [
            {
                "id": grant.grant_id,
                "name": name,
                "hosts": hosts,
                "created_at": _iso(grant.created_at),
                "last_used_at": _iso(grant.last_used_at),
                "workspaces": {
                    slug: level.value for slug, level in sorted(grant.workspaces.items())
                },
            }
            for grant in grants
            for name, hosts in [_client_display(grant.client_info)]
        ],
        "cli_sessions": [
            {
                "id": item.session_id,
                "grant_id": item.grant_id,
                "client_name": _client_display(item.client_info)[0],
                "workspace": item.workspace,
                "level": item.level.value,
                "created_at": _iso(item.created_at),
                "expires_at": _iso(item.expires_at),
            }
            for item in cli_sessions
        ],
    }


def _str_field(body: dict[str, Any], key: str) -> str:
    value = body.get(key)
    return value.strip() if isinstance(value, str) else ""


def _verify_token(
    config: Config, http_transport: httpx2.BaseTransport | None, slug: str, token: str
) -> tuple[User, NewWorkspace]:
    if not slug or not token:
        raise ApiError("Enter both a workspace slug and a token.")
    with Client(config.openhexa_url, slug, token, http_transport=http_transport) as client:
        try:
            info = client.get_workspace()
            user = client.get_user()
        except AuthenticationError as err:
            raise ApiError(
                f"OpenHEXA rejected the token for workspace '{slug}'. It may have expired or been "
                "revoked, so try copying it again from Account → Access tokens."
            ) from err
        except NotFoundError as err:
            raise ApiError(
                f"Workspace '{slug}' was not found. Check the slug, and that the token gives "
                "access to this workspace."
            ) from err
        except APIError as err:
            raise ApiError(f"{err}. Try again in a few minutes.") from err
        except OpenHexaError as err:
            raise ApiError(f"Could not check the token for workspace '{slug}'. {err}") from err
    return user, NewWorkspace(info.slug, info.name, token)


def _verify_rows(
    config: Config,
    http_transport: httpx2.BaseTransport | None,
    rows: list[tuple[str, str, Level]],
) -> tuple[User, list[NewWorkspace], dict[str, Level]]:
    user: User | None = None
    workspaces: list[NewWorkspace] = []
    levels: dict[str, Level] = {}
    for slug, token, level in rows:
        owner, workspace = _verify_token(config, http_transport, slug, token)
        if user is not None and owner.id != user.id:
            raise ApiError(
                f"The token for workspace '{slug}' belongs to a different OpenHEXA user than "
                "the other tokens. Use tokens from your own account."
            )
        user = owner
        workspaces.append(workspace)
        levels[workspace.slug] = level
    if user is None:
        raise ApiError("Enter at least one workspace slug and token.")
    return user, workspaces, levels


def _parse_connect_rows(
    raw: Any,
) -> tuple[list[tuple[str, str, Level]], list[tuple[str, Level]]]:
    if not isinstance(raw, list):
        raise ApiError("Provide a list of workspaces to connect.")
    new_rows: list[tuple[str, str, Level]] = []
    reused_rows: list[tuple[str, Level]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ApiError("Each workspace entry must be an object.")
        slug = _str_field(item, "slug")
        token = _str_field(item, "token")
        reuse = bool(item.get("reuse"))
        if reuse:
            if not slug:
                raise ApiError("Select a workspace slug to reuse.")
            if slug in seen:
                raise ApiError(f"Workspace '{slug}' is listed more than once.")
            seen.add(slug)
            reused_rows.append((slug, _parse_level(item.get("preset", DEFAULT_LEVEL.value))))
            continue
        if not slug and not token:
            continue
        if not slug or not token:
            raise ApiError("Enter both a slug and a token for each workspace.")
        if slug in seen:
            raise ApiError(f"Workspace '{slug}' is listed more than once.")
        seen.add(slug)
        level = _parse_level(item.get("preset", DEFAULT_LEVEL.value))
        new_rows.append((slug, token, level))
    if not new_rows and not reused_rows:
        raise ApiError("Select or enter at least one workspace to connect.")
    if len(new_rows) + len(reused_rows) > MAX_WORKSPACES:
        raise ApiError(f"Connect at most {MAX_WORKSPACES} workspaces at once.")
    return new_rows, reused_rows


def _parse_workspace_levels(raw_map: Any) -> dict[str, Level | None]:
    if not isinstance(raw_map, dict):
        raise ApiError("Expected `workspaces` object mapping slugs to levels or null")
    levels: dict[str, Level | None] = {}
    for slug, preset_value in raw_map.items():
        if not isinstance(slug, str) or not slug:
            raise ApiError("Workspace slug must be a non-empty string")
        levels[slug] = None if preset_value is None else _parse_level(preset_value)
    return levels


def _client_display(raw_info: str) -> tuple[str, str]:
    """Return `(client_name, redirect_hosts)` from stored OAuth client JSON."""
    client = OAuthClientInformationFull.model_validate_json(raw_info)
    name = client.client_name or "An unnamed client"
    hosts = ", ".join(sorted({urlsplit(str(uri)).netloc for uri in client.redirect_uris or []}))
    return name, hosts


def _parse_level(value: object) -> Level:
    if not isinstance(value, str):
        raise ApiError("Permission level must be a string")
    try:
        return Level(value)
    except ValueError:
        valid = ", ".join(p.id.value for p in PRESETS)
        raise ApiError(f"Unknown permission level '{value}'. Expected one of: {valid}") from None


async def _read_json_object(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise ApiError("Request body must be valid JSON") from None
    if not isinstance(body, dict):
        raise ApiError("Request body must be a JSON object")
    return body


def _preset_payloads() -> list[dict[str, str]]:
    return [
        {
            "id": preset.id.value,
            "label": preset.label,
            "summary": preset.summary,
            "description": preset.description,
        }
        for preset in PRESETS
    ]


def _json_ok(data: Any, *, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=API_HEADERS)


def _json_error(message: str, *, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=API_HEADERS)


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def _iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()
