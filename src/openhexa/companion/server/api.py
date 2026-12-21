"""JSON API routes (`/api/connect`, `/api/account/*`) and static SPA serving for the React UI."""

import hashlib
import hmac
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

# Cookie holding the signed account session ID.
SESSION_COOKIE = "companion_session"
# Most workspaces `/api/connect` accepts in one authorization flow.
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
    dist = dist_dir or _find_dist_dir()

    def sign_cookie(session_id: str) -> str:
        sig = hmac.new(session_key, session_id.encode(), hashlib.sha256).hexdigest()
        return f"{session_id}.{sig}"

    def parse_cookie(request: Request) -> str | None:
        session_id, _, signature = request.cookies.get(SESSION_COOKIE, "").rpartition(".")
        if not session_id:
            return None
        expected = hmac.new(session_key, session_id.encode(), hashlib.sha256).hexdigest()
        return session_id if hmac.compare_digest(signature, expected) else None

    def set_cookie(response: Response, session_id: str) -> None:
        response.set_cookie(
            SESSION_COOKIE,
            sign_cookie(session_id),
            max_age=SESSION_LIFETIME,
            secure=secure_cookie,
            httponly=True,
            samesite="lax",
        )

    def clear_cookie(response: Response) -> None:
        response.delete_cookie(SESSION_COOKIE, secure=secure_cookie, httponly=True, samesite="lax")

    def check_origin(request: Request) -> None:
        origin = request.headers.get("origin")
        if origin is None or _origin(origin) != allowed_origin:
            raise ApiError("Cross-origin request rejected", status=403)

    async def current_session(request: Request) -> tuple[str | None, Session | None]:
        session_id = parse_cookie(request)
        if session_id is None:
            return None, None
        session = await anyio.to_thread.run_sync(store.get_session, session_id)
        return (session_id, session) if session is not None else (None, None)

    async def require_session(request: Request) -> Session | Response:
        try:
            check_origin(request)
        except ApiError as err:
            return _json_error(err.message, status=err.status)
        _session_id, session = await current_session(request)
        if session is None:
            return _json_error("Sign in with a workspace token to manage your account.", status=401)
        return session

    async def account_payload(session: Session | None) -> dict[str, Any]:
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
            "grants": [_grant_view(grant) for grant in grants],
            "cli_sessions": [_cli_session_view(item) for item in cli_sessions],
        }

    # OAuth `/connect` endpoints.

    async def get_connect(request: Request) -> Response:
        request_id = request.query_params.get("request", "")
        pending = await anyio.to_thread.run_sync(store.get_pending, request_id)
        if pending is None:
            return _json_error(
                "This connection request is unknown or has expired. "
                "Go back to your AI client and connect again.",
                status=404,
            )
        client_info = await anyio.to_thread.run_sync(store.get_client, pending.client_id)
        if client_info is None:
            return _json_error("This connection request is unknown or has expired.", status=404)
        client = OAuthClientInformationFull.model_validate_json(client_info)
        params = AuthorizationParams.model_validate_json(pending.params)
        return _json_ok(
            {
                "request_id": request_id,
                "client_name": client.client_name or "An unnamed application",
                "redirect_host": urlsplit(str(params.redirect_uri)).netloc,
                "openhexa_host": urlsplit(config.openhexa_url).netloc,
                "openhexa_url": config.openhexa_url,
                "default_preset": DEFAULT_LEVEL.value,
                "presets": _preset_payloads(),
            }
        )

    async def submit_connect(request: Request) -> Response:
        try:
            check_origin(request)
            body = await _read_json_object(request)
        except ApiError as err:
            return _json_error(err.message, status=err.status)

        request_id = str(body.get("request", ""))
        pending = await anyio.to_thread.run_sync(store.get_pending, request_id)
        if pending is None:
            return _json_error(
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

        try:
            rows = _parse_connect_rows(body.get("workspaces"))
            user, workspaces, levels = await anyio.to_thread.run_sync(
                _verify_rows, config, http_transport, rows
            )
        except ApiError as err:
            return _json_error(err.message, status=err.status)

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
            return _json_error("This connection request has expired.", status=404)
        # Sign the browser into `/account` so the user can adjust levels or revoke sessions.
        session_id = await anyio.to_thread.run_sync(store.create_session, user.id, user.email)
        response = _json_ok({"redirect_url": redirect_url(code=code)})
        set_cookie(response, session_id)
        return response

    # Account management endpoints.

    async def get_account(request: Request) -> Response:
        _session_id, session = await current_session(request)
        return _json_ok(await account_payload(session))

    async def add_workspace(request: Request) -> Response:
        try:
            check_origin(request)
            body = await _read_json_object(request)
            slug = str(body.get("slug", "")).strip()
            token = str(body.get("token", "")).strip()
            user, workspace = await anyio.to_thread.run_sync(
                _verify_token, config, http_transport, slug, token
            )
        except ApiError as err:
            return _json_error(err.message, status=err.status)

        await anyio.to_thread.run_sync(store.save_workspace, user.id, workspace)
        session_id, session = await current_session(request)
        active = Session(user.id, user.email)
        new_session_id: str | None = None
        if session is None or session.user_id != user.id:
            if session_id is not None:
                await anyio.to_thread.run_sync(store.delete_session, session_id)
            new_session_id = await anyio.to_thread.run_sync(
                store.create_session, user.id, user.email
            )

        response = _json_ok(await account_payload(active))
        if new_session_id is not None:
            set_cookie(response, new_session_id)
        return response

    async def forget_workspace(request: Request) -> Response:
        session = await require_session(request)
        if isinstance(session, Response):
            return session
        slug = request.path_params["slug"]
        await anyio.to_thread.run_sync(store.forget_workspace, session.user_id, slug)
        return _json_ok(await account_payload(session))

    async def update_grant_workspaces(request: Request) -> Response:
        session = await require_session(request)
        if isinstance(session, Response):
            return session
        grant_id = request.path_params["grant_id"]
        try:
            body = await _read_json_object(request)
            slugs, access = _parse_workspace_levels(grant_id, body.get("workspaces"))
        except ApiError as err:
            return _json_error(err.message, status=err.status)
        await anyio.to_thread.run_sync(
            store.set_grant_workspaces, session.user_id, [grant_id], slugs, access
        )
        return _json_ok(await account_payload(session))

    async def disconnect_grant(request: Request) -> Response:
        session = await require_session(request)
        if isinstance(session, Response):
            return session
        grant_id = request.path_params["grant_id"]
        await anyio.to_thread.run_sync(store.revoke_user_grant, session.user_id, grant_id)
        return _json_ok(await account_payload(session))

    async def revoke_cli_session(request: Request) -> Response:
        session = await require_session(request)
        if isinstance(session, Response):
            return session
        session_id = request.path_params["session_id"]
        await anyio.to_thread.run_sync(store.revoke_cli_session, session.user_id, session_id)
        return _json_ok(await account_payload(session))

    async def revoke_all_cli_sessions(request: Request) -> Response:
        session = await require_session(request)
        if isinstance(session, Response):
            return session
        await anyio.to_thread.run_sync(store.revoke_all_cli_sessions, session.user_id)
        return _json_ok(await account_payload(session))

    async def logout(request: Request) -> Response:
        try:
            check_origin(request)
        except ApiError as err:
            return _json_error(err.message, status=err.status)
        session_id, _session = await current_session(request)
        if session_id is not None:
            await anyio.to_thread.run_sync(store.delete_session, session_id)
        response = _json_ok(await account_payload(None))
        clear_cookie(response)
        return response

    # Static React SPA routes.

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
        Route("/api/connect", get_connect, methods=["GET"]),
        Route("/api/connect", submit_connect, methods=["POST"]),
        Route("/api/account", get_account, methods=["GET"]),
        Route("/api/account/workspaces", add_workspace, methods=["POST"]),
        Route("/api/account/workspaces/{slug:str}", forget_workspace, methods=["DELETE"]),
        Route(
            "/api/account/grants/{grant_id:str}/workspaces",
            update_grant_workspaces,
            methods=["PUT"],
        ),
        Route("/api/account/grants/{grant_id:str}", disconnect_grant, methods=["DELETE"]),
        Route("/api/account/cli-sessions/{session_id:str}", revoke_cli_session, methods=["DELETE"]),
        Route("/api/account/cli-sessions", revoke_all_cli_sessions, methods=["DELETE"]),
        Route("/api/account/logout", logout, methods=["POST"]),
        Route("/", spa_home, methods=["GET"]),
        Route("/account", spa_index, methods=["GET"]),
        Route("/connect", spa_index, methods=["GET"]),
        Route("/favicon.png", spa_asset, methods=["GET"]),
        Route("/logo.svg", spa_asset, methods=["GET"]),
    ]
    if dist is not None and (dist / "assets").is_dir():
        routes.append(Mount("/assets", StaticFiles(directory=dist / "assets"), name="assets"))
    return routes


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
        slug = str(item.get("slug", "")).strip()
        token = str(item.get("token", "")).strip()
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


def _parse_workspace_levels(
    grant_id: str, raw_map: Any
) -> tuple[list[str], dict[tuple[str, str], Level]]:
    if not isinstance(raw_map, dict):
        raise ApiError("Expected `workspaces` object mapping slugs to levels or null")
    access: dict[tuple[str, str], Level] = {}
    slugs: list[str] = []
    for slug, preset_value in raw_map.items():
        if not isinstance(slug, str) or not slug:
            raise ApiError("Workspace slug must be a non-empty string")
        slugs.append(slug)
        if preset_value is not None:
            access[(grant_id, slug)] = _parse_level(preset_value)
    return slugs, access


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


def _grant_view(grant: UserGrant) -> dict[str, Any]:
    client = OAuthClientInformationFull.model_validate_json(grant.client_info)
    hosts = sorted({urlsplit(str(uri)).netloc for uri in client.redirect_uris or []})
    return {
        "id": grant.grant_id,
        "name": client.client_name or "An unnamed application",
        "hosts": ", ".join(hosts),
        "created_at": _iso(grant.created_at),
        "last_used_at": _iso(grant.last_used_at),
        "workspaces": {slug: level.value for slug, level in sorted(grant.workspaces.items())},
    }


def _cli_session_view(item: ActiveCliSession) -> dict[str, Any]:
    client = OAuthClientInformationFull.model_validate_json(item.client_info)
    return {
        "id": item.session_id,
        "grant_id": item.grant_id,
        "client_name": client.client_name or "An unnamed application",
        "workspace": item.workspace,
        "level": item.level.value,
        "created_at": _iso(item.created_at),
        "expires_at": _iso(item.expires_at),
    }


def _find_dist_dir() -> Path | None:
    for candidate in (_PACKAGED_FRONTEND, _REPO_FRONTEND):
        if (candidate / "index.html").is_file():
            return candidate
    return None


def _json_ok(data: Any, *, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=API_HEADERS)


def _json_error(message: str, *, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=API_HEADERS)


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def _iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()
