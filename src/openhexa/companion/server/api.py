"""JSON API routes and static SPA serving for the `/connect` and `/account` web UI.

Two browser flows are served alongside the compiled React app:

  /api/connect  (GET/POST)  ──▶ OAuth consent: verify workspace tokens, complete grant,
                                set signed session cookie, return client redirect URL
  /api/account* (GET/POST/  ──▶ Manage saved workspace tokens, per-client permission
                 PUT/DELETE)    levels, OAuth grants and active CLI sessions (cookie auth)
"""

import hashlib
import hmac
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

from openhexa.companion import Client, OpenHexaError, User
from openhexa.companion.server.config import DEFAULT_LEVEL, PRESETS, SKILL_URL, Config, Level
from openhexa.companion.server.store import (
    SESSION_LIFETIME,
    ActiveCliSession,
    NewWorkspace,
    Session,
    Store,
    StoredWorkspace,
    UserGrant,
)

SESSION_COOKIE = "companion_session"
MAX_WORKSPACES = 20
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
    dist = dist_dir or next(
        (d for d in (_PACKAGED_FRONTEND, _REPO_FRONTEND) if (d / "index.html").is_file()), None
    )

    async def get_connect(request: Request) -> Response:
        request_id = request.query_params.get("request", "")
        pending = await anyio.to_thread.run_sync(store.get_pending, request_id)
        if pending is None:
            raise ApiError(
                "This connection request is unknown or has expired. "
                "Go back to your AI client and connect again.",
                status=404,
            )
        client_info = await anyio.to_thread.run_sync(store.get_client, pending.client_id)
        if client_info is None:
            raise ApiError("This connection request is unknown or has expired.", status=404)
        client_name, _ = _client_display(client_info)
        params = AuthorizationParams.model_validate_json(pending.params)
        return _json_ok(
            {
                "request_id": request_id,
                "client_name": client_name,
                "redirect_host": urlsplit(str(params.redirect_uri)).netloc,
                "openhexa_host": urlsplit(config.openhexa_url).netloc,
                "openhexa_url": config.openhexa_url,
                "default_preset": DEFAULT_LEVEL.value,
                "presets": _preset_payloads(),
            }
        )

    async def submit_connect(request: Request) -> Response:
        _check_origin(request, allowed_origin)
        body = await _read_json_object(request)
        request_id = _str_field(body, "request")
        pending = await anyio.to_thread.run_sync(store.get_pending, request_id)
        if pending is None:
            raise ApiError(
                "This connection request is unknown or has expired. "
                "Go back to your AI client and connect again.",
                status=404,
            )
        params = AuthorizationParams.model_validate_json(pending.params)

        def redirect_url(**result: str) -> str:
            return construct_redirect_uri(
                str(params.redirect_uri), **result, state=params.state, iss=config.public_url
            )

        if body.get("action") == "cancel":
            await anyio.to_thread.run_sync(store.delete_pending, request_id)
            return _json_ok({"redirect_url": redirect_url(error="access_denied")})

        rows = _parse_connect_rows(body.get("workspaces"))
        user, workspaces, levels = await anyio.to_thread.run_sync(
            _verify_rows, config, http_transport, rows
        )
        code = await anyio.to_thread.run_sync(
            lambda: store.complete_pending(
                request_id,
                user_id=user.id,
                user_email=user.email,
                workspaces=workspaces,
                levels=levels,
            )
        )
        if code is None:
            raise ApiError("This connection request has expired.", status=404)
        # Sign the browser into `/account` so the user can adjust levels or revoke sessions.
        session_id = await anyio.to_thread.run_sync(store.create_session, user.id, user.email)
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
        await anyio.to_thread.run_sync(store.save_workspace, user.id, workspace)
        session_id, session = await _current_session(request, store, session_key)
        active = Session(user.id, user.email)
        new_session_id: str | None = None
        if session is None or session.user_id != user.id:
            if session_id is not None:
                await anyio.to_thread.run_sync(store.delete_session, session_id)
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
        Route("/", spa_home, methods=["GET"]),
        Route("/account", spa_index, methods=["GET"]),
        Route("/connect", spa_index, methods=["GET"]),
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
        raise ApiError("Sign in with a workspace token to manage your account.", status=401)
    return session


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
            "skill_url": SKILL_URL,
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
        except OpenHexaError as err:
            raise ApiError(f"Workspace '{slug}': {err}") from err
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
                f"The token for workspace '{slug}' belongs to another OpenHEXA user "
                "than the other tokens. All tokens must be your own."
            )
        user = owner
        workspaces.append(workspace)
        levels[workspace.slug] = level
    if user is None:
        raise ApiError("Enter at least one workspace slug and token.")
    return user, workspaces, levels


def _parse_connect_rows(raw: Any) -> list[tuple[str, str, Level]]:
    if not isinstance(raw, list):
        raise ApiError("Provide a list of workspaces to connect.")
    rows: list[tuple[str, str, Level]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ApiError("Each workspace entry must be an object.")
        slug = _str_field(item, "slug")
        token = _str_field(item, "token")
        if not slug and not token:
            continue
        if not slug or not token:
            raise ApiError("Enter both a workspace slug and a token for each row.")
        if slug in seen:
            raise ApiError("Each workspace can only be entered once.")
        seen.add(slug)
        level = _parse_level(item.get("preset", DEFAULT_LEVEL.value))
        rows.append((slug, token, level))
    if not rows:
        raise ApiError("Enter at least one workspace slug and token.")
    if len(rows) > MAX_WORKSPACES:
        raise ApiError(f"Connect at most {MAX_WORKSPACES} workspaces at once.")
    return rows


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
    name = client.client_name or "An unnamed application"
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
        {"id": preset.id.value, "label": preset.label, "description": preset.description}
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
