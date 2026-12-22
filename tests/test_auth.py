"""End-to-end tests for local Companion OAuth login, `Client.from_env()` and `hexa auth`."""

import json
import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import anyio.from_thread
import httpx2
import pytest
from click.testing import CliRunner

from openhexa.companion import AuthenticationError, Client, InvalidInputError
from openhexa.companion import auth as companion_auth
from openhexa.companion.cli import main
from openhexa.companion.server.app import build_app
from openhexa.companion.server.config import Config
from openhexa.companion.server.store import Store

PUBLIC_URL = "https://companion.test"


def _fake_openhexa() -> httpx2.MockTransport:
    def handle(request: httpx2.Request) -> httpx2.Response:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        if token != "alice-cases":
            return httpx2.Response(401)
        body = json.loads(request.content)
        if "me {" in body["query"]:
            return httpx2.Response(
                200, json={"data": {"me": {"user": {"id": "alice", "email": "alice@example.org"}}}}
            )
        slug = body["variables"]["workspace"]
        ws = (
            {
                "slug": "cases",
                "name": "Cases",
                "description": "# Cases",
                "configuration": {},
                "dockerImage": None,
            }
            if slug == "cases"
            else None
        )
        return httpx2.Response(200, json={"data": {"workspace": ws}})

    return httpx2.MockTransport(handle)


class _AsgiSyncTransport(httpx2.BaseTransport):
    """Bridges sync `httpx2.Client` calls directly to an ASGI app for end-to-end tests."""

    def __init__(self, portal: anyio.from_thread.BlockingPortal, app: Any) -> None:
        self._portal = portal
        self._app = app

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        async def send() -> tuple[int, list[tuple[str, str]], bytes]:
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(self._app), base_url=PUBLIC_URL, timeout=10
            ) as client:
                resp = await client.request(
                    request.method,
                    str(request.url),
                    headers=request.headers,
                    content=request.content,
                )
                return resp.status_code, list(resp.headers.multi_items()), resp.content

        status, headers, content = self._portal.call(send)
        return httpx2.Response(status, headers=headers, content=content)


@contextmanager
def _companion_server() -> Generator[tuple[Store, httpx2.BaseTransport]]:
    config = Config(
        public_url=PUBLIC_URL,
        openhexa_url="https://openhexa.test",
        secret_key="s" * 32,
        database=":memory:",
    )
    store = Store(config.database, config.fernet_key())
    app = build_app(config, store, _fake_openhexa())
    try:
        with (
            anyio.from_thread.start_blocking_portal() as portal,
            portal.wrap_async_context_manager(app.router.lifespan_context(app)),
        ):
            yield store, _AsgiSyncTransport(portal, app)
    finally:
        store.close()


def _approve_in_browser(
    transport: httpx2.BaseTransport,
    authorize_url: str,
    *,
    workspaces: list[dict[str, object]],
) -> str:
    """Simulate a user approving `/authorize` → `/connect` and return the final redirect URL."""
    with httpx2.Client(base_url=f"{PUBLIC_URL}/", transport=transport, timeout=10) as browser:
        authz = browser.get(authorize_url)
        assert authz.status_code == 302, authz.text
        req_id = parse_qs(urlsplit(authz.headers["location"]).query)["request"][0]
        submitted = browser.post(
            "/api/connect",
            headers={"Origin": PUBLIC_URL},
            json={"request": req_id, "action": "connect", "workspaces": workspaces},
        )
        assert submitted.status_code == 200, submitted.text
        return str(submitted.json()["redirect_url"])


@pytest.fixture
def isolated_auth_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for key in ("OPENHEXA_URL", "OPENHEXA_WORKSPACE", "OPENHEXA_TOKEN", "SSH_CONNECTION"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    return tmp_path


def test_loopback_login_and_client_from_env_auto_refresh(isolated_auth_dirs: Path):
    with _companion_server() as (store, transport):

        def open_browser(authorize_url: str) -> bool:
            redirect = _approve_in_browser(
                transport,
                authorize_url,
                workspaces=[{"slug": "cases", "token": "alice-cases", "preset": "write"}],
            )
            # Hit the real local loopback callback server opened by `companion_auth.login()`.
            with httpx2.Client(timeout=5) as browser:
                resp = browser.get(redirect)
                assert resp.status_code == 200
            return True

        workspaces = companion_auth.login(
            PUBLIC_URL,
            client_name="Test Laptop",
            open_browser=open_browser,
            http_transport=transport,
        )
        assert [ws.slug for ws in workspaces] == ["cases"]

        # Stored file is 0600 and never contains the real OpenHEXA token.
        saved_file = companion_auth.auth_path()
        assert saved_file.is_file()
        assert stat.S_IMODE(saved_file.stat().st_mode) == 0o600
        assert "alice-cases" not in saved_file.read_text(encoding="utf-8")

        # `.env` holds only OPENHEXA_WORKSPACE (no URL, no token); Client.from_env() auto-mints.
        env_file = isolated_auth_dirs / ".env"
        env_file.write_text("OPENHEXA_WORKSPACE=cases\n", encoding="utf-8")
        with Client.from_env(env_file=env_file, http_transport=transport) as client:
            assert client.get_workspace().slug == "cases"

            # Revoke active hcs_* sessions and expire OAuth access token -> transparent refresh.
            assert store.revoke_all_cli_sessions("alice") == 1
            raw = json.loads(saved_file.read_text(encoding="utf-8"))
            raw["logins"][PUBLIC_URL]["access_expires_at"] = 0
            saved_file.write_text(json.dumps(raw), encoding="utf-8")

            assert client.get_workspace().name == "Cases"


@pytest.mark.usefixtures("isolated_auth_dirs")
def test_copy_code_headless_login_status_and_logout(monkeypatch: pytest.MonkeyPatch):
    with _companion_server() as (_store, transport):

        def prompt_code(authorize_url: str) -> str:
            redirect = _approve_in_browser(
                transport,
                authorize_url,
                workspaces=[{"slug": "cases", "token": "alice-cases", "preset": "read_only"}],
            )
            assert redirect.startswith(f"{PUBLIC_URL}/cli/callback?")
            qs = parse_qs(urlsplit(redirect).query)
            return f"{qs['code'][0]}.{qs['state'][0]}"

        workspaces = companion_auth.login(
            PUBLIC_URL,
            no_browser=True,
            prompt_code=prompt_code,
            http_transport=transport,
        )
        assert [(ws.slug, ws.level) for ws in workspaces] == [("cases", "read_only")]

        # Reject mismatched state on pasted code.
        with pytest.raises(AuthenticationError, match="state mismatch"):
            companion_auth.login(
                PUBLIC_URL,
                no_browser=True,
                prompt_code=lambda _url: "some-code.wrong-state",
                http_transport=transport,
            )

        # CLI `hexa auth status` and `hexa auth logout` work through the saved login.
        orig_list = companion_auth.list_workspaces
        orig_logout = companion_auth.logout
        monkeypatch.setattr(
            companion_auth,
            "list_workspaces",
            lambda url, **kw: orig_list(url, http_transport=transport, **kw),
        )
        monkeypatch.setattr(
            companion_auth,
            "logout",
            lambda url=None, **kw: orig_logout(url, http_transport=transport, **kw),
        )

        runner = CliRunner()
        status_res = runner.invoke(main, ["auth", "status", "--json"])
        assert status_res.exit_code == 0, status_res.output
        parsed = json.loads(status_res.stdout)
        assert parsed[0]["url"] == PUBLIC_URL
        assert parsed[0]["workspaces"][0]["slug"] == "cases"

        logout_res = runner.invoke(main, ["auth", "logout", "--json"])
        assert logout_res.exit_code == 0, logout_res.output
        assert json.loads(logout_res.stdout) == {"logged_out": [PUBLIC_URL]}
        assert companion_auth.saved_urls() == []


def test_from_env_explicit_token_takes_precedence_over_login(isolated_auth_dirs: Path):
    env_file = isolated_auth_dirs / ".env"
    env_file.write_text(
        "OPENHEXA_URL=https://direct.example.org\nOPENHEXA_WORKSPACE=direct-ws\n",
        encoding="utf-8",
    )
    # Write a dummy local login to ensure explicit OPENHEXA_TOKEN still wins.
    companion_auth.auth_path().parent.mkdir(parents=True, exist_ok=True)
    companion_auth.auth_path().write_text(
        json.dumps(
            {
                "logins": {
                    PUBLIC_URL: {
                        "client_id": "c",
                        "client_secret": None,
                        "access_token": "a",
                        "access_expires_at": 9999999999,
                        "refresh_token": "r",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    seen_tokens: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen_tokens.append(request.headers["Authorization"])
        return httpx2.Response(
            200,
            json={
                "data": {
                    "workspace": {
                        "slug": "direct-ws",
                        "name": "Direct",
                        "description": "",
                        "configuration": {},
                        "dockerImage": None,
                    }
                }
            },
        )

    env = {**os.environ, "OPENHEXA_TOKEN": "explicit-token"}
    with Client.from_env(
        env_file=env_file, env=env, http_transport=httpx2.MockTransport(handle)
    ) as client:
        assert client.url == "https://direct.example.org"
        assert client.get_workspace().slug == "direct-ws"
    assert seen_tokens == ["Bearer explicit-token"]


def test_saved_session_cli_flow_and_precedence(isolated_auth_dirs: Path):
    runner = CliRunner()
    bad = runner.invoke(main, ["auth", "login", PUBLIC_URL, "--token", "hcs_only"])
    assert bad.exit_code == 2

    res = runner.invoke(
        main,
        ["auth", "login", PUBLIC_URL, "--workspace", "cases", "--token", "hcs_secret_ro", "--json"],
    )
    assert res.exit_code == 0, res.output
    assert "hcs_secret_ro" not in res.output
    assert json.loads(res.stdout) == {"url": PUBLIC_URL, "workspace": "cases"}

    session_file = companion_auth.session_path()
    assert session_file.is_file()
    assert stat.S_IMODE(session_file.stat().st_mode) == 0o600

    # Resolves automatically with no env vars or .env.
    missing_env = isolated_auth_dirs / "missing.env"
    creds = companion_auth.resolve_credentials(env_file=missing_env, env={})
    assert (creds.url, creds.workspace, creds.token) == (PUBLIC_URL, "cases", "hcs_secret_ro")

    # Explicit workspace mismatch does not silently fall back to the saved session.
    with pytest.raises(InvalidInputError, match="OPENHEXA_TOKEN"):
        companion_auth.resolve_credentials(
            env_file=missing_env, env={"OPENHEXA_WORKSPACE": "other-ws"}
        )

    # Upgrading to a write session overwrites the saved token cleanly.
    res = runner.invoke(
        main,
        ["auth", "login", PUBLIC_URL, "--workspace", "cases", "--token", "hcs_secret_rw"],
    )
    assert res.exit_code == 0, res.output
    assert "hcs_secret_rw" not in res.output
    creds = companion_auth.resolve_credentials(env_file=missing_env, env={})
    assert creds.token == "hcs_secret_rw"

    # `hexa auth status` shows it and `hexa auth logout` clears it.
    status_res = runner.invoke(main, ["auth", "status", "--json"])
    assert status_res.exit_code == 0, status_res.output
    assert json.loads(status_res.stdout) == [
        {"url": PUBLIC_URL, "status": "session", "workspace": "cases"}
    ]

    logout_res = runner.invoke(main, ["auth", "logout", "--json"])
    assert logout_res.exit_code == 0, logout_res.output
    assert json.loads(logout_res.stdout) == {
        "logged_out": [],
        "cleared_session": {"url": PUBLIC_URL, "workspace": "cases"},
    }
    assert not session_file.exists()
