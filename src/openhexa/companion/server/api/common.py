"""Shared auth cookies, Origin/CSRF checks, token verification and JSON helpers for `/api/*`."""

import hashlib
import hmac
from typing import Any
from urllib.parse import urlsplit

import anyio.to_thread
import httpx2
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from openhexa.companion import Client, OpenHexaError, User
from openhexa.companion.server.config import Config
from openhexa.companion.server.policy import PRESETS, Preset
from openhexa.companion.server.store import SESSION_LIFETIME, NewWorkspace, Session, Store

# Cookie holding the signed account session ID.
SESSION_COOKIE = "companion_session"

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


class ApiError(Exception):
    """A client-facing API error returned as JSON `{"error": message}`."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class SessionAuth:
    """Signs, verifies and clears account session cookies and enforces same-origin writes."""

    def __init__(self, config: Config, store: Store) -> None:
        self._config = config
        self._store = store
        self._session_key = config.derive_key("session")
        self._allowed_origin = _origin(config.public_url)

    async def current_session(self, request: Request) -> tuple[str | None, Session | None]:
        """Return `(session_id, session)` if the request holds a valid, unexpired cookie."""
        session_id = self._parse_cookie(request)
        if session_id is None:
            return None, None
        session = await anyio.to_thread.run_sync(self._store.grants.get_session, session_id)
        if session is None:
            return None, None
        return session_id, session

    def check_origin(self, request: Request) -> None:
        """Require same-origin `Origin` on mutating requests to block CSRF."""
        origin = request.headers.get("origin")
        if origin is None or _origin(origin) != self._allowed_origin:
            raise ApiError("Cross-origin request rejected", status=403)

    def set_cookie(self, response: Response, session_id: str) -> None:
        secure = urlsplit(self._config.public_url).scheme == "https"
        response.set_cookie(
            SESSION_COOKIE,
            self._sign(session_id),
            max_age=SESSION_LIFETIME,
            secure=secure,
            httponly=True,
            samesite="lax",
        )

    def clear_cookie(self, response: Response) -> None:
        secure = urlsplit(self._config.public_url).scheme == "https"
        response.delete_cookie(
            SESSION_COOKIE,
            secure=secure,
            httponly=True,
            samesite="lax",
        )

    def _sign(self, session_id: str) -> str:
        return f"{session_id}.{self._signature(session_id)}"

    def _parse_cookie(self, request: Request) -> str | None:
        session_id, _, signature = request.cookies.get(SESSION_COOKIE, "").rpartition(".")
        if not session_id or not hmac.compare_digest(signature, self._signature(session_id)):
            return None
        return session_id

    def _signature(self, session_id: str) -> str:
        return hmac.new(self._session_key, session_id.encode(), hashlib.sha256).hexdigest()


def verify_token(
    config: Config, http_transport: httpx2.BaseTransport | None, slug: str, token: str
) -> tuple[User, NewWorkspace]:
    """Verify with OpenHEXA that `token` opens workspace `slug`, returning its user and info."""
    if not slug or not token:
        raise ApiError("Enter both a workspace slug and a token.")
    with Client(config.openhexa_url, slug, token, http_transport=http_transport) as client:
        try:
            info = client.get_workspace()
            user = client.get_user()
        except OpenHexaError as err:
            raise ApiError(f"Workspace '{slug}': {err}") from err
    return user, NewWorkspace(info.slug, info.name, token)


async def read_json_object(request: Request) -> dict[str, Any]:
    """Parse a JSON object body from `request`, raising `ApiError` if invalid."""
    try:
        body = await request.json()
    except ValueError:
        raise ApiError("Request body must be valid JSON") from None
    if not isinstance(body, dict):
        raise ApiError("Request body must be a JSON object")
    return body


def parse_preset(value: object) -> Preset:
    """Validate a preset name sent by the client."""
    if not isinstance(value, str):
        raise ApiError("Permission preset must be a string")
    try:
        return Preset(value)
    except ValueError:
        valid = ", ".join(p.id.value for p in PRESETS)
        raise ApiError(f"Unknown permission preset '{value}'. Expected one of: {valid}") from None


def preset_payloads() -> list[dict[str, Any]]:
    """Serialize all presets for the frontend UI."""
    return [
        {
            "id": preset.id.value,
            "label": preset.label,
            "description": preset.description,
            "capabilities": sorted(cap.value for cap in preset.capabilities),
        }
        for preset in PRESETS
    ]


def json_ok(data: Any, *, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=API_HEADERS)


def json_error(message: str, *, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=API_HEADERS)


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"
