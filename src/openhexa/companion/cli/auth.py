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
@json_option
@pass_client
def login(
    client: LazyClient, url: str | None, name: str | None, no_browser: bool, as_json: bool
) -> None:
    """Sign in to an OpenHEXA Companion server via browser OAuth.

    Saves a rotating OAuth refresh token in ~/.config/openhexa/auth.json so `hexa` and
    `Client.from_env()` auto-mint short-lived proxy sessions without storing OpenHEXA
    workspace tokens in .env. Revoke this device anytime on the Companion /account page.
    """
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
    """Show saved OpenHEXA Companion logins and connected workspaces."""
    saved = companion_auth.saved_urls()
    if url is not None:
        target = companion_auth.normalize_url(url)
        urls = [target] if target in saved else []
    else:
        urls = saved

    if not urls:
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

    if as_json:
        print_json(entries)
        return
    for entry in entries:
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
    """Revoke and remove a saved Companion login (or all logins by default)."""
    removed = companion_auth.logout(url)
    if not removed:
        if url is not None:
            note(f"Not logged in to {companion_auth.normalize_url(url)}.")
        else:
            note("Not logged in to any OpenHEXA Companion.")
    else:
        for base_url in removed:
            note(f"Logged out from {base_url}")
    if as_json:
        print_json({"logged_out": removed})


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
