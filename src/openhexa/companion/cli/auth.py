"""`hexa auth` commands: browser OAuth login to Companion, status and logout."""

import os
from typing import Any

import click

from openhexa.companion import OpenHexaError
from openhexa.companion import auth as companion_auth
from openhexa.companion.cli.common import (
    LazyClient,
    json_option,
    note,
    pass_client,
    print_json,
    print_table,
)


@click.group()
def auth() -> None:
    """Sign in to OpenHEXA Companion and manage local logins."""


@auth.command()
@click.argument("url", required=False)
@click.option(
    "--name",
    help="Label shown for this device on the Companion account page. Defaults to this hostname.",
)
@click.option(
    "--no-browser",
    is_flag=True,
    help="Print the authorization URL and paste the one-time code instead of opening a local "
    "browser callback (also used automatically over SSH).",
)
@click.option(
    "--workspace",
    help="Workspace slug for saving a non-interactive session with --token.",
)
@click.option(
    "--token",
    help="Session token to save in ~/.config/openhexa/session.json (0600) instead of running "
    "browser OAuth. Requires --workspace.",
)
@json_option
@pass_client
def login(
    client: LazyClient,
    url: str | None,
    name: str | None,
    no_browser: bool,
    workspace: str | None,
    token: str | None,
    as_json: bool,
) -> None:
    """Sign in to OpenHEXA Companion via browser OAuth, or save a session token.

    Without --token, runs browser OAuth and saves a rotating refresh token in
    ~/.config/openhexa/auth.json so `hexa` and `Client.from_env()` auto-mint short-lived
    proxy sessions without storing OpenHEXA workspace tokens in .env. With --workspace
    and --token, saves that session directly in ~/.config/openhexa/session.json (0600)
    as a fallback when OPENHEXA_* env vars, .env, and browser logins are not set.
    """
    if token is not None or workspace is not None:
        if token is None or workspace is None:
            raise click.UsageError("Pass both --workspace and --token to save a session.")
        if name is not None or no_browser:
            raise click.UsageError("--name and --no-browser only apply to browser OAuth login.")
        target = _resolve_login_url(url, client)
        saved = companion_auth.save_session(target, workspace, token)
        if as_json:
            print_json({"url": saved.url, "workspace": saved.workspace})
            return
        note(f"Saved session for {saved.workspace} on {saved.url}")
        return

    target = _resolve_login_url(url, client)
    base_url = companion_auth.normalize_url(target)
    use_copy_code = no_browser or companion_auth.is_headless()

    def on_url(authorize_url: str) -> None:
        if use_copy_code:
            note(f"Open this URL in any browser to sign in:\n  {authorize_url}")
        else:
            note(f"Opening browser to sign in at {base_url}…")
            note(f"If the browser does not open, visit:\n  {authorize_url}")

    def prompt_code(_authorize_url: str) -> str:
        return click.prompt("Paste the authorization code from your browser", err=True)

    workspaces = companion_auth.login(
        base_url,
        client_name=name,
        no_browser=use_copy_code,
        on_url=on_url,
        prompt_code=prompt_code if use_copy_code else None,
    )
    note(f"Logged in to {base_url} ({len(workspaces)} workspace(s))")
    if as_json:
        print_json({"url": base_url, "workspaces": workspaces})
        return
    if workspaces:
        print_table(
            [(ws.slug, ws.level, ws.name) for ws in workspaces],
            ("workspace", "level", "name"),
        )


@auth.command()
@click.argument("url", required=False)
@json_option
def status(url: str | None, as_json: bool) -> None:
    """Show saved OpenHEXA Companion logins, sessions and connected workspaces."""
    target = companion_auth.normalize_url(url) if url is not None else None
    saved = companion_auth.saved_urls()
    if target is not None:
        urls = [target] if target in saved else []
    else:
        urls = saved
    saved_sess = companion_auth.saved_session()
    if saved_sess is not None and target is not None and saved_sess.url != target:
        saved_sess = None

    if not urls and saved_sess is None:
        note("Not logged in to any OpenHEXA Companion. Run `hexa auth login <url>` to sign in.")
        if as_json:
            print_json([])
        return

    entries: list[dict[str, Any]] = []
    for base_url in urls:
        try:
            workspaces = companion_auth.list_workspaces(base_url)
            entries.append({"url": base_url, "status": "connected", "workspaces": workspaces})
        except OpenHexaError as err:
            entries.append(
                {"url": base_url, "status": "error", "error": str(err), "workspaces": []}
            )
    if saved_sess is not None:
        entries.append(
            {"url": saved_sess.url, "status": "session", "workspace": saved_sess.workspace}
        )

    if as_json:
        print_json(entries)
        return
    for entry in entries:
        if entry["status"] == "session":
            click.echo(f"{entry['url']}  (temporary session: {entry['workspace']})")
            continue
        if entry["status"] != "connected":
            click.echo(f"{entry['url']}  (error: {entry['error']})")
            continue
        click.echo(entry["url"])
        workspaces = entry["workspaces"]
        if not workspaces:
            note("  No workspaces connected.")
            continue
        print_table(
            [
                (ws.slug, ws.level, "token expired" if ws.token_rejected else "ok", ws.name)
                for ws in workspaces
            ],
            ("workspace", "level", "token", "name"),
        )


@auth.command()
@click.argument("url", required=False)
@json_option
def logout(url: str | None, as_json: bool) -> None:
    """Revoke saved Companion logins and clear any saved temporary session."""
    removed = companion_auth.logout(url)
    cleared = companion_auth.clear_session(url)
    if not removed and cleared is None:
        if url is not None:
            note(f"Not logged in to {companion_auth.normalize_url(url)}.")
        else:
            note("Not logged in to any OpenHEXA Companion.")
    else:
        for base_url in removed:
            note(f"Logged out from {base_url}")
        if cleared is not None:
            note(f"Cleared saved session for {cleared.workspace} on {cleared.url}")
    if as_json:
        payload: dict[str, Any] = {"logged_out": removed}
        if cleared is not None:
            payload["cleared_session"] = {"url": cleared.url, "workspace": cleared.workspace}
        print_json(payload)


def _resolve_login_url(url: str | None, client: LazyClient) -> str:
    if url:
        return url
    if env_url := os.environ.get("OPENHEXA_URL"):
        return env_url
    if client.env_file.is_file():
        env_values = companion_auth.read_env_file(client.env_file)
        if file_url := env_values.get("OPENHEXA_URL"):
            return file_url
    saved = companion_auth.saved_urls()
    if len(saved) == 1:
        return saved[0]
    raise click.UsageError(
        "Pass the Companion URL, for example `hexa auth login https://companion.openhexa.org`"
    )
