"""Local Companion OAuth login, cached proxy sessions and credential resolution.

Stores rotating OAuth tokens and short-lived `hcs_*` proxy sessions in `~/.config/openhexa/auth.json`
(`0600`), shared by `hexa` and `Client.from_env()`. Updates use an advisory file lock so concurrent
commands do not race on rotating refresh tokens.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2

from openhexa.companion.transport import (
    APIError,
    AuthenticationError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
)

try:
    import fcntl
except ImportError:  # pragma: no cover — Windows fallback
    fcntl = None  # type: ignore[assignment]

ENV_KEYS = ("OPENHEXA_URL", "OPENHEXA_WORKSPACE", "OPENHEXA_TOKEN")
SESSION_REFRESH_MARGIN = 300
ACCESS_REFRESH_MARGIN = 60
DEFAULT_HTTP_TIMEOUT = 30.0
DEFAULT_CALLBACK_TIMEOUT = 300.0
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class CachedSession:
    """Short-lived `hcs_*` proxy session token for one workspace."""

    session_id: str
    token: str = field(repr=False)
    workspace: str
    level: str
    expires_at: float


@dataclass(frozen=True)
class ConnectedWorkspace:
    """One workspace reachable through a local Companion login."""

    slug: str
    name: str
    level: str
    token_rejected: bool = False


@dataclass(frozen=True)
class SavedSession:
    """One standalone CLI session saved by `hexa auth login --token`."""

    url: str
    workspace: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class ResolvedCredentials:
    """Credentials resolved for `Client.from_env()` and the `hexa` CLI."""

    url: str
    workspace: str
    token: str = field(repr=False)
    refresh_token: Callable[[], str] | None = field(default=None, repr=False)
    is_companion_login: bool = False


def auth_path() -> Path:
    """Path to the local `0600` credentials file, respecting XDG and macOS conventions."""
    if xdg := os.environ.get("XDG_CONFIG_HOME"):
        base = Path(xdg) / "openhexa"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "openhexa"
    else:
        base = Path.home() / ".config" / "openhexa"
    return base / "auth.json"


def session_path() -> Path:
    """Path to the `0600` saved CLI session file, next to `auth.json`."""
    return auth_path().with_name("session.json")


def save_session(url: str, workspace: str, token: str) -> SavedSession:
    """Save a temporary CLI session in `~/.config/openhexa/session.json` (`0600`)."""
    base_url = normalize_url(url)
    ws = workspace.strip()
    tok = token.strip()
    if not ws:
        raise InvalidInputError("Workspace slug must not be empty")
    if not tok:
        raise InvalidInputError("Session token must not be empty")
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_private_json(path, {"url": base_url, "workspace": ws, "token": tok})
    return SavedSession(url=base_url, workspace=ws, token=tok)


def saved_session() -> SavedSession | None:
    """Return the temporary CLI session saved by `hexa auth login --token`, if any."""
    path = session_path()
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(
        isinstance(data.get(k), str) and data[k] for k in ("url", "workspace", "token")
    ):
        raise InvalidInputError(f"Invalid session file {path}: expected url, workspace, token")
    return SavedSession(url=data["url"], workspace=data["workspace"], token=data["token"])


def clear_session(url: str | None = None) -> SavedSession | None:
    """Remove the saved CLI session (if it matches `url`, or unconditionally when `url` is None)."""
    session = saved_session()
    if session is None:
        return None
    if url is not None and session.url != normalize_url(url):
        return None
    session_path().unlink(missing_ok=True)
    return session


def normalize_url(url: str) -> str:
    """Validate and normalize a Companion or OpenHEXA base URL."""
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise InvalidInputError(f"Invalid URL '{url}': expected http(s)://host")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK_HOSTS:
        raise InvalidInputError(f"URL '{url}' must use HTTPS unless it points to localhost")
    if parts.query or parts.fragment:
        raise InvalidInputError(f"URL '{url}' must not contain a query string or fragment")
    return url.strip().rstrip("/")


def is_headless(env: Mapping[str, str] = os.environ) -> bool:
    """Return `True` when a local desktop browser is unlikely to reach loopback."""
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY") or env.get("SSH_CLIENT"):
        return True
    return sys.platform.startswith("linux") and not (
        env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")
    )


def saved_urls() -> list[str]:
    """Return sorted Companion base URLs with a saved local login."""
    return sorted(_read_logins())


def login(
    url: str,
    *,
    client_name: str | None = None,
    no_browser: bool = False,
    open_browser: Callable[[str], bool] | None = None,
    prompt_code: Callable[[str], str] | None = None,
    on_url: Callable[[str], None] | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    callback_timeout: float = DEFAULT_CALLBACK_TIMEOUT,
    http_transport: httpx2.BaseTransport | None = None,
) -> list[ConnectedWorkspace]:
    """Run PKCE OAuth 2.1 login against Companion and store the rotating refresh token."""
    base_url = normalize_url(url)
    callback = None if no_browser else _CallbackServer()
    redirect_uri = f"{base_url}/cli/callback" if callback is None else callback.url

    verifier = secrets.token_urlsafe(32)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode("ascii")
        .rstrip("=")
    )
    state = secrets.token_urlsafe(24)
    server_started = False
    try:
        with httpx2.Client(
            base_url=f"{base_url}/", timeout=timeout, transport=http_transport
        ) as http:
            try:
                reg = http.post(
                    "register",
                    json={
                        "client_name": client_name or f"hexa CLI ({socket.gethostname()})",
                        "redirect_uris": [redirect_uri],
                        "grant_types": ["authorization_code", "refresh_token"],
                        "response_types": ["code"],
                        "token_endpoint_auth_method": "none",
                    },
                )
            except httpx2.TransportError as err:
                raise APIError(f"Could not reach Companion at {base_url}: {err}") from err
            if reg.status_code not in {200, 201}:
                raise APIError(
                    f"Companion at {base_url} rejected OAuth registration "
                    f"(HTTP {reg.status_code}): {_extract_error(reg)}"
                )
            client_id = str(reg.json()["client_id"])

            authorize_url = f"{base_url}/authorize?" + urlencode(
                {
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "response_type": "code",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "state": state,
                }
            )
            if on_url is not None:
                on_url(authorize_url)

            if callback is not None:
                threading.Thread(target=callback.serve_forever, daemon=True).start()
                server_started = True
                (open_browser or webbrowser.open)(authorize_url)
                code = callback.wait_for_code(state, timeout=callback_timeout)
            else:
                if prompt_code is None:
                    raise AuthenticationError("A code prompt callback is required with no_browser")
                code = _parse_pasted_code(prompt_code(authorize_url), expected_state=state)

            tokens = _post_token(
                http,
                base_url,
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "code_verifier": verifier,
                },
            )
    finally:
        if callback is not None:
            if server_started:
                callback.shutdown()
            callback.server_close()

    with _edit_logins() as logins:
        logins[base_url] = {
            "client_id": client_id,
            "access_token": tokens["access_token"],
            "access_expires_at": time.time() + float(tokens.get("expires_in", 3600)),
            "refresh_token": tokens["refresh_token"],
            "sessions": {},
        }
    return list_workspaces(base_url, timeout=timeout, http_transport=http_transport)


def list_workspaces(
    url: str,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    http_transport: httpx2.BaseTransport | None = None,
) -> list[ConnectedWorkspace]:
    """List workspaces reachable through a saved Companion login."""
    base_url = normalize_url(url)
    with _edit_logins() as logins:
        body = _api_request(
            logins,
            base_url,
            "GET",
            "api/cli/workspaces",
            timeout=timeout,
            http_transport=http_transport,
        )
    return [
        ConnectedWorkspace(
            slug=item["slug"],
            name=item["name"],
            level=item["level"],
            token_rejected=bool(item.get("token_rejected", False)),
        )
        for item in body.get("workspaces", [])
    ]


def mint_session(
    url: str,
    workspace: str,
    *,
    level: str | None = None,
    cache: bool = True,
    force_refresh: bool = False,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    http_transport: httpx2.BaseTransport | None = None,
) -> CachedSession:
    """Return a cached or freshly minted `hcs_*` proxy session for `workspace`."""
    base_url = normalize_url(url)
    key = f"{workspace}:{level or ''}"
    with _edit_logins() as logins:
        entry = logins.get(base_url)
        if cache and not force_refresh and isinstance(entry, dict):
            cached = (entry.get("sessions") or {}).get(key)
            if isinstance(cached, dict) and float(cached["expires_at"]) > (
                time.time() + SESSION_REFRESH_MARGIN
            ):
                return CachedSession(
                    session_id=str(cached["session_id"]),
                    token=str(cached["token"]),
                    workspace=str(cached["workspace"]),
                    level=str(cached["level"]),
                    expires_at=float(cached["expires_at"]),
                )

        payload = {"workspace": workspace, **({"level": level} if level is not None else {})}
        body = _api_request(
            logins,
            base_url,
            "POST",
            "api/cli/sessions",
            json_body=payload,
            timeout=timeout,
            http_transport=http_transport,
        )
        session = CachedSession(
            session_id=body["session_id"],
            token=body["token"],
            workspace=body["workspace"],
            level=body["level"],
            expires_at=datetime.fromisoformat(body["expires_at"]).timestamp(),
        )
        if cache:
            now = time.time()
            sessions = {
                k: v
                for k, v in (logins[base_url].get("sessions") or {}).items()
                if float(v.get("expires_at", 0.0)) > now
            }
            sessions[key] = {
                "session_id": session.session_id,
                "token": session.token,
                "workspace": session.workspace,
                "level": session.level,
                "expires_at": session.expires_at,
            }
            logins[base_url]["sessions"] = sessions
        return session


def revoke_session(
    url: str,
    session_id: str,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    http_transport: httpx2.BaseTransport | None = None,
) -> bool:
    """Revoke one `hcs_*` session minted under the local Companion login."""
    base_url = normalize_url(url)
    with _edit_logins() as logins:
        body = _api_request(
            logins,
            base_url,
            "DELETE",
            f"api/cli/sessions/{session_id}",
            timeout=timeout,
            http_transport=http_transport,
        )
    return bool(body.get("revoked", False))


def pull_connection_secrets(
    url: str,
    workspace: str,
    connection: str,
    *,
    no_browser: bool = False,
    open_browser: Callable[[str], bool] | None = None,
    on_url: Callable[[str], None] | None = None,
    poll_interval: float = 1.5,
    approval_timeout: float = 600.0,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    http_transport: httpx2.BaseTransport | None = None,
) -> dict[str, Any]:
    """Request one-time browser approval to read secret fields of one connection."""
    base_url = normalize_url(url)
    with _edit_logins() as logins:
        created = _api_request(
            logins,
            base_url,
            "POST",
            "api/cli/secret-requests",
            json_body={"workspace": workspace, "connection": connection},
            timeout=timeout,
            http_transport=http_transport,
        )
    request_id = str(created["id"])
    approve_url = str(created["approve_url"])
    if on_url is not None:
        on_url(approve_url)
    if not no_browser:
        (open_browser or webbrowser.open)(approve_url)

    deadline = time.monotonic() + approval_timeout
    while True:
        with _edit_logins() as logins:
            polled = _api_request(
                logins,
                base_url,
                "GET",
                f"api/cli/secret-requests/{request_id}",
                timeout=timeout,
                http_transport=http_transport,
            )
        status = polled.get("status")
        if status == "approved":
            return dict(polled["connection"])
        if status == "denied":
            raise PermissionDeniedError(
                f"Approval denied for reading secrets of connection '{connection}'."
            )
        if status != "pending" or time.monotonic() >= deadline:
            raise AuthenticationError(
                f"Timed out waiting for approval to read secrets of connection '{connection}'."
            )
        time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))


def logout(
    url: str | None = None,
    *,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    http_transport: httpx2.BaseTransport | None = None,
) -> list[str]:
    """Revoke and forget one saved Companion login, or all logins if `url` is omitted."""
    target = normalize_url(url) if url is not None else None
    with _edit_logins() as logins:
        urls = [target] if target is not None and target in logins else []
        if target is None:
            urls = sorted(logins)
        for base_url in urls:
            entry = logins.pop(base_url)
            try:
                with httpx2.Client(
                    base_url=f"{base_url}/", timeout=timeout, transport=http_transport
                ) as http:
                    http.post(
                        "revoke",
                        data={
                            "token": str(entry["refresh_token"]),
                            "token_type_hint": "refresh_token",
                            "client_id": str(entry["client_id"]),
                        },
                    )
            except httpx2.TransportError:
                pass
        return urls


def read_env_file(path: Path) -> dict[str, str]:
    """Parse `OPENHEXA_*` assignments from a `.env` file."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.removeprefix("export ").partition("=")
        if sep and (key := key.strip()) in ENV_KEYS:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key] = value
    return values


def resolve_credentials(
    *,
    workspace: str | None = None,
    url: str | None = None,
    env_file: Path | str | None = Path(".env"),
    env: Mapping[str, str] | None = None,
    level: str | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    http_transport: httpx2.BaseTransport | None = None,
) -> ResolvedCredentials:
    """Resolve OpenHEXA credentials from explicit args, env vars, `.env` or `hexa auth login`."""
    env_map = os.environ if env is None else env
    file_path = Path(env_file) if env_file is not None else None
    values = read_env_file(file_path) if file_path is not None and file_path.is_file() else {}
    values |= {key: env_map[key] for key in ENV_KEYS if env_map.get(key)}
    if url is not None:
        values["OPENHEXA_URL"] = url
    if workspace is not None:
        values["OPENHEXA_WORKSPACE"] = workspace

    resolved_url = values.get("OPENHEXA_URL")
    resolved_ws = values.get("OPENHEXA_WORKSPACE")
    resolved_token = values.get("OPENHEXA_TOKEN")

    if resolved_token:
        if resolved_url and resolved_ws:
            return ResolvedCredentials(
                url=resolved_url, workspace=resolved_ws, token=resolved_token
            )
        missing = [k for k in ("OPENHEXA_URL", "OPENHEXA_WORKSPACE") if not values.get(k)]
        raise InvalidInputError(_missing_message(missing, file_path))

    # No explicit token: fall back to a matching local Companion login.
    logins = _read_logins()
    matched = None
    if resolved_url:
        normalized = normalize_url(resolved_url)
        matched = normalized if normalized in logins else None
    elif len(logins) == 1:
        matched = next(iter(logins))

    if matched and resolved_ws:
        session = mint_session(
            matched, resolved_ws, level=level, timeout=timeout, http_transport=http_transport
        )
        return ResolvedCredentials(
            url=matched,
            workspace=resolved_ws,
            token=session.token,
            refresh_token=lambda: (
                mint_session(
                    matched,
                    resolved_ws,
                    level=level,
                    force_refresh=True,
                    timeout=timeout,
                    http_transport=http_transport,
                ).token
            ),
            is_companion_login=True,
        )

    # Lowest-priority fallback: a standalone session saved via `hexa auth login --token`.
    standalone = saved_session()
    if standalone is not None:
        url_matches = not resolved_url or normalize_url(resolved_url) == standalone.url
        ws_matches = not resolved_ws or resolved_ws == standalone.workspace
        if url_matches and ws_matches:
            return ResolvedCredentials(
                url=standalone.url, workspace=standalone.workspace, token=standalone.token
            )

    missing = [
        k
        for k, v in (
            ("OPENHEXA_URL", resolved_url or matched),
            ("OPENHEXA_WORKSPACE", resolved_ws),
            ("OPENHEXA_TOKEN", matched),
        )
        if not v
    ]
    raise InvalidInputError(_missing_message(missing, file_path))


def _missing_message(missing: list[str], env_file: Path | None) -> str:
    where = f" in {env_file}" if env_file is not None else ""
    return (
        f"Missing {', '.join(missing)}. Run `hexa auth login <companion-url>` to sign in "
        f"through OpenHEXA Companion (then set OPENHEXA_WORKSPACE{where}), or set them as "
        f"environment variables{where}, for example:\n\n"
        "  OPENHEXA_URL=https://app.openhexa.org\n"
        "  OPENHEXA_WORKSPACE=my-workspace\n"
        "  OPENHEXA_TOKEN=<token from the workspace settings>"
    )


def _post_token(http: httpx2.Client, base_url: str, form: dict[str, str]) -> dict[str, Any]:
    try:
        response = http.post("token", data=form)
    except httpx2.TransportError as err:
        raise APIError(f"Could not reach Companion at {base_url}: {err}") from err
    if response.status_code in {400, 401}:
        raise AuthenticationError(
            f"Companion at {base_url} rejected the login: {_extract_error(response)}"
        )
    if response.status_code != 200:
        raise APIError(
            f"Companion at {base_url} returned HTTP {response.status_code} during token exchange"
        )
    body = response.json()
    if not body.get("access_token") or not body.get("refresh_token"):
        raise APIError(f"Companion at {base_url} returned an incomplete token response")
    return body


def _api_request(
    logins: dict[str, dict[str, Any]],
    base_url: str,
    method: str,
    path: str,
    *,
    json_body: Mapping[str, Any] | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
    http_transport: httpx2.BaseTransport | None = None,
) -> dict[str, Any]:
    entry = logins.get(base_url)
    if entry is None:
        raise AuthenticationError(f"Not logged in to {base_url}. Run `hexa auth login {base_url}`.")

    def refresh_oauth(http: httpx2.Client) -> None:
        try:
            tokens = _post_token(
                http,
                base_url,
                {
                    "grant_type": "refresh_token",
                    "refresh_token": str(entry["refresh_token"]),
                    "client_id": str(entry["client_id"]),
                },
            )
        except AuthenticationError as err:
            raise AuthenticationError(
                f"Login for {base_url} expired or was revoked. Run `hexa auth login {base_url}`."
            ) from err
        entry["access_token"] = tokens["access_token"]
        entry["access_expires_at"] = time.time() + float(tokens.get("expires_in", 3600))
        entry["refresh_token"] = tokens["refresh_token"]

    def send(http: httpx2.Client) -> httpx2.Response:
        try:
            return http.request(
                method,
                path,
                headers={"Authorization": f"Bearer {entry['access_token']}"},
                json=dict(json_body) if json_body is not None else None,
            )
        except httpx2.TransportError as err:
            raise APIError(f"Could not reach Companion at {base_url}: {err}") from err

    with httpx2.Client(base_url=f"{base_url}/", timeout=timeout, transport=http_transport) as http:
        if float(entry.get("access_expires_at", 0.0)) <= time.time() + ACCESS_REFRESH_MARGIN:
            refresh_oauth(http)
        response = send(http)
        if response.status_code == 401:
            refresh_oauth(http)
            response = send(http)

    if response.status_code == 401:
        raise AuthenticationError(
            f"Login for {base_url} expired or was revoked. Run `hexa auth login {base_url}`."
        )
    if response.status_code == 403:
        raise PermissionDeniedError(_extract_error(response))
    if response.status_code == 404:
        raise NotFoundError(_extract_error(response))
    if response.status_code >= 400:
        raise APIError(
            f"Companion at {base_url} returned HTTP {response.status_code}: "
            f"{_extract_error(response)}"
        )
    return response.json()


def _parse_pasted_code(raw: str, *, expected_state: str) -> str:
    text = raw.strip()
    if text.startswith(("http://", "https://")):
        qs = parse_qs(urlsplit(text).query)
        if err := (qs.get("error") or [""])[0]:
            raise AuthenticationError(f"Authorization failed: {err}")
        code, state = (qs.get("code") or [""])[0], (qs.get("state") or [""])[0]
    else:
        code, sep, state = text.partition(".")
        if not sep:
            raise AuthenticationError("Invalid code: paste the `code.state` value from the browser")
    if not code or not hmac.compare_digest(state, expected_state):
        raise AuthenticationError("Authorization state mismatch: run `hexa auth login` again")
    return code


def _extract_error(response: httpx2.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        for key in ("error_description", "error", "message"):
            if isinstance(body.get(key), str) and body[key]:
                return body[key]
    return response.text.strip() or f"HTTP {response.status_code}"


def _read_logins() -> dict[str, dict[str, Any]]:
    path = auth_path()
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("logins", {}), dict):
        raise InvalidInputError(f"Invalid credentials file {path}: expected a JSON object")
    return dict(data.get("logins", {}))


def _write_private_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write `payload` as JSON with `0600` permissions."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def _edit_logins() -> Generator[dict[str, dict[str, Any]]]:
    """Lock `auth.json`, yield mutable `logins` dict, and atomically write (`0600`) if changed."""
    path = auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
        logins = _read_logins()
        before = json.dumps(logins, sort_keys=True)
        yield logins
        if json.dumps(logins, sort_keys=True) != before:
            _write_private_json(path, {"logins": logins})
    finally:
        if fcntl is not None:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


class _CallbackServer(ThreadingHTTPServer):
    """Temporary `127.0.0.1` server catching the OAuth redirect during `hexa auth login`."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _CallbackHandler)
        self.url = f"http://127.0.0.1:{self.server_port}/callback"
        self._event = threading.Event()
        self._query: dict[str, list[str]] = {}

    def record(self, query: dict[str, list[str]]) -> None:
        if not self._event.is_set():
            self._query = query
            self._event.set()

    def wait_for_code(self, expected_state: str, *, timeout: float) -> str:
        if not self._event.wait(timeout):
            raise AuthenticationError("Timed out waiting for browser authorization")
        if err := (self._query.get("error") or [""])[0]:
            msg = "Authorization was cancelled" if err == "access_denied" else f"Auth failed: {err}"
            raise AuthenticationError(msg)
        code, state = (self._query.get("code") or [""])[0], (self._query.get("state") or [""])[0]
        if not code or not hmac.compare_digest(state, expected_state):
            raise AuthenticationError("Authorization state mismatch: run `hexa auth login` again")
        return code


class _CallbackHandler(BaseHTTPRequestHandler):
    server: _CallbackServer  # pyrefly: ignore[bad-override-mutable-attribute]

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        qs = parse_qs(parsed.query)
        self.server.record(qs)
        title = "Authorization cancelled" if qs.get("error") else "Logged in to OpenHEXA"
        body = (
            f"<!doctype html><title>{title}</title><h1>{title}</h1><p>Close this tab.</p>".encode()
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
